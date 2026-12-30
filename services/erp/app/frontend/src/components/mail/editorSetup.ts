import { generateHTML, generateJSON } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";

/** One list for the editor and for the quote under it, so that what the quote
 *  shows is what the editor would have made of it. StarterKit 3 brings the link
 *  extension itself; adding a second one only earned a console warning. */
export const MAIL_EXTENSIONS = [StarterKit.configure({ link: { openOnClick: false } })];

/** HTML reduced to what the editor's schema knows: paragraphs, lists, links,
 *  bold, quotes. Table layout, images and styles go.
 *
 *  This is what a quoted original has always been turned into. It used to happen
 *  implicitly, because the quote lived inside the editor. */
export function toEditorHtml(html: string): string {
  return generateHTML(generateJSON(html, MAIL_EXTENSIONS), MAIL_EXTENSIONS);
}
