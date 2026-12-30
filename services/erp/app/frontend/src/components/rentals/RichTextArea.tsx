import { forwardRef, useEffect, useImperativeHandle } from "react";
import { useEditor, EditorContent } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import Link from "@tiptap/extension-link";
import Image from "@tiptap/extension-image";
import Icon from "@/components/Icon";
import { TOUCH_TARGET } from "@/components/ui";

export interface RichTextAreaHandle {
  /** Insert raw text (e.g. a {{placeholder}}) at the caret. */
  insertText: (text: string) => void;
}

/** A readable label for a URL that is being inserted without selected text.
 *
 *  Last path segment with separators turned into spaces, else the host. A naked
 *  URL in the middle of a sentence reads badly and wraps worse, and in a
 *  newsletter it is the thing a reader has to decide about at a glance. */
function labelFor(url: string): string {
  try {
    const parsed = new URL(url);
    const last = parsed.pathname.split("/").filter(Boolean).pop();
    if (!last) return parsed.host;
    return decodeURIComponent(last).replace(/[-_]+/g, " ").replace(/\.\w+$/, "");
  } catch {
    // Not a URL the browser can parse (a mailto:, a typo). Use it verbatim
    // rather than inventing something.
    return url;
  }
}

/** An `alt` derived from the file name, so nobody has to be asked for one.
 *
 *  ⚠️ **The second prompt is gone on the operator’s call (2026-08-18)** — he inserted a
 *  description, saw the image render normally in his own client, and concluded
 *  it was never shown. **Half right, and the other half is why `alt` did not
 *  simply disappear with the prompt:** it is exactly what a reader sees while
 *  images are BLOCKED, which is the default in Outlook and common in Gmail for
 *  a sender not yet trusted. So the people who see it are the ones who see
 *  nothing else.
 *
 *  Deriving it costs nobody a step and gets it right often enough, because
 *  WordPress file names are usually written by a human:
 *  `sunset-over-the-ridge-1024x768.jpg` → "sunset over the ridge". The size
 *  suffix WordPress appends to its variants is stripped, since "1024x768" is
 *  the one part that describes nothing.
 *
 *  Where the file name is meaningless (`IMG_4821.jpg`), so is the result — that
 *  is honest rather than good, and it is still better than an empty alt for a
 *  reader with images off. */
function altFromUrl(url: string): string {
  try {
    const file = new URL(url).pathname.split("/").filter(Boolean).pop() ?? "";
    return decodeURIComponent(file)
      .replace(/\.\w+$/, "")           // extension
      .replace(/-\d+x\d+$/, "")        // the WordPress size variant suffix
      .replace(/[-_]+/g, " ")
      .trim();
  } catch {
    return "";
  }
}

/** Slim TipTap wrapper for template-ish HTML (guest email templates, team
 *  signature) — same StarterKit+Link setup as the mail ReplyEditor, without
 *  its mail-specific plumbing. Controlled via value/onChange. */
const RichTextArea = forwardRef<RichTextAreaHandle, {
  value: string;
  onChange: (html: string) => void;
  minHeightClass?: string;
  placeholder?: string;
  /** Show the image button and load the Image node (MK-3 feedback, 2026-08-18).
   *
   *  ⚠️ OPT-IN, and that is the point. This editor is shared by the guest email
   *  templates and the team signature, where a remote image is a liability
   *  rather than a feature: those mails go to guests and customers, and a
   *  foreign URL in them is one more thing that can rot or leak a read receipt.
   *  Only the newsletter composer asks for it, because a newsletter without
   *  photographs is not a newsletter.
   *
   *  Without this flag the Image node is not even registered, so a pasted
   *  `<img>` is dropped on parse — the shared surfaces cannot acquire images by
   *  accident. */
  allowImages?: boolean;
}>(function RichTextArea(
  { value, onChange, minHeightClass = "min-h-32", allowImages = false },
  ref,
) {
  const editor = useEditor({
    extensions: [
      StarterKit,
      Link.configure({ openOnClick: false }),
      // `inline: false` — a newsletter photograph is a block, not a character in
      // a sentence. `allowBase64: false` so nobody pastes a megabyte of data
      // URI into a body that goes to 92 people; the whole point is that the
      // image lives on the web host, not in the mail.
      ...(allowImages
        ? [
            Image.configure({
              inline: false,
              allowBase64: false,
              // ⚠️ A `width` ATTRIBUTE, not just the shell's `max-width` CSS.
              // Outlook renders through Word, which ignores `max-width` on
              // images — a 2000px photograph would blow the 600px body apart
              // for exactly the readers least likely to tell us. 552 is the
              // shell's content width (600 minus 2×24 padding).
              //
              // The trade-off, stated because it is real: a deliberately small
              // image gets stretched to full width too. That is the right
              // default for a newsletter, where the images are gallery
              // photographs; if a small one is ever wanted, this is the line
              // that has to grow a choice.
              HTMLAttributes: { width: 552 },
            }),
          ]
        : []),
    ],
    content: value || "<p></p>",
    onUpdate: ({ editor: e }) => onChange(e.getHTML()),
    editorProps: {
      attributes: {
        // ⚠️ `rich-text`, NOT `prose-sm`. This said `prose-sm` from Session 9
        // until MK-5, and `@tailwindcss/typography` is not installed — so the
        // class emitted nothing while Preflight flattened every list the bullet
        // button produced. See the block in `index.css` for the full story.
        class: `rich-text focus:outline-none ${minHeightClass} px-3 py-2 text-sm text-gray-800`,
      },
    },
  });

  // External value swap (scope switch in the template editor) → sync in.
  useEffect(() => {
    if (!editor) return;
    if (editor.getHTML() !== (value || "<p></p>") && !editor.isFocused) {
      editor.commands.setContent(value || "<p></p>", { emitUpdate: false });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editor, value]);

  useImperativeHandle(ref, () => ({
    insertText: (text: string) => {
      editor?.chain().focus().insertContent(text).run();
    },
  }), [editor]);

  /** Turn the selection into a link — or, with nothing selected, INSERT one.
   *
   *  The insert branch is new (the operator, 2026-08-17: "mir ist nicht klar, wie ich
   *  einen hyperlink schön hinterlege"). Before it, clicking the button without
   *  a selection ran `setLink` against an empty range, which is a no-op: the
   *  prompt appeared, the URL was typed, and nothing whatsoever happened. A
   *  button that silently does nothing is the worst kind, because it teaches
   *  the wrong lesson about the tool.
   *
   *  Now: with text selected the selection becomes the link, without one the
   *  link is inserted with a readable label — the last path segment, or the
   *  host if there is none. `https://tenant-b.example/en/blog/team-complete`
   *  becomes "team complete" rather than the naked URL, which is what a
   *  newsletter wants in a sentence. */
  function setLink() {
    if (!editor) return;
    const previous = editor.getAttributes("link").href as string | undefined;
    const url = window.prompt("Link URL", previous ?? "https://");
    if (url === null) return;
    if (url === "") {
      editor.chain().focus().unsetLink().run();
      return;
    }
    if (editor.state.selection.empty) {
      editor
        .chain()
        .focus()
        .insertContent({
          type: "text",
          text: labelFor(url),
          marks: [{ type: "link", attrs: { href: url } }],
        })
        .run();
      return;
    }
    editor.chain().focus().setLink({ href: url }).run();
  }

  /** Insert an image by URL (MK-3 feedback, 2026-08-18).
   *
   *  **A URL, deliberately not an upload.** The images belong on
   *  `tenant-b.example`, where the operator uploads them for the gallery and the blog
   *  anyway (his proposal, and it is the right one for a reason beyond
   *  convenience): that host is not our box. An image served from
   *  `erp.example.org` would be dead during the 04:30 reboot and during
   *  any outage — in a mail that can still be opened years later. Nothing extra
   *  gets hosted, and nothing extra can break.
   *
   *  ⚠️ Two things the prompt says out loud, because both cost something real:
   *  WordPress serves the ORIGINAL under the plain filename, often several
   *  megabytes, and its sized variants (`…-1024x768.jpg`) are the ones to use.
   *  And an image deleted or renamed in WordPress later leaves a hole in mails
   *  that already went out — a remote image is a promise about a URL.
   *
   *  The mail shell already carries `img { max-width: 100%; height: auto; }`,
   *  so a wide photograph scales to the 600px body by itself.
   */
  function insertImage() {
    if (!editor) return;
    const url = window.prompt(
      "Image URL — use a link from your website's media library, and pick a "
        + "sized version (…-1024x768.jpg) rather than the full-size original.",
      "https://",
    );
    if (!url) return;
    editor.chain().focus().setImage({ src: url, alt: altFromUrl(url) }).run();
  }

  // Bold, italic, link, bullets: seven 25px buttons a few pixels apart, which
  // was the single densest cluster of small targets in the app (28 findings on
  // /rentals/guest-templates alone). A formatting toolbar is exactly where a
  // mis-tap costs the most, because it silently changes the text you are
  // writing rather than navigating somewhere you can come back from.
  const btn = (active: boolean) =>
    `px-2 py-0.5 rounded text-xs transition-colors inline-flex items-center justify-center ${TOUCH_TARGET} ${
      active ? "bg-gray-200 text-gray-900" : "text-gray-500 hover:bg-gray-100"
    }`;

  // Same frame as the Textarea primitive (raised surface, strong border, accent
  // focus ring) — it IS a text field, just one with a toolbar.
  return (
    <div className="border border-border-strong rounded-lg bg-card-raised focus-within:border-accent-500 focus-within:ring-1 focus-within:ring-accent-500">
      <div className="flex items-center gap-1 border-b border-border px-2 py-1">
        <button type="button" onClick={() => editor?.chain().focus().toggleBold().run()}
          className={btn(Boolean(editor?.isActive("bold")))} title="Bold"><strong>B</strong></button>
        <button type="button" onClick={() => editor?.chain().focus().toggleItalic().run()}
          className={btn(Boolean(editor?.isActive("italic")))} title="Italic"><em>I</em></button>
        <button aria-label="Link" type="button" onClick={setLink}
          className={btn(Boolean(editor?.isActive("link")))}
          title="Link: select text to turn it into a link, or click with nothing selected to insert one"><Icon name="link" inline /></button>
        <button type="button" onClick={() => editor?.chain().focus().toggleBulletList().run()}
          className={btn(Boolean(editor?.isActive("bulletList")))} title="Bullet list">•≡</button>
        {allowImages && (
          <button aria-label="Image" type="button" onClick={insertImage}
            className={btn(Boolean(editor?.isActive("image")))}
            title="Image: paste a media URL from your website. Use a sized version, not the full-size original."><Icon name="image" inline /></button>
        )}
      </div>
      <EditorContent editor={editor} />
    </div>
  );
});

export default RichTextArea;
