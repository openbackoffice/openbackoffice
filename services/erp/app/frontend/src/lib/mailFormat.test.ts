import { describe, it, expect } from "vitest";
import { isInlineReferenced, visibleAttachments } from "@/lib/mailFormat";
import type { MailAttachment } from "@/lib/types";

/** FB10 Teil 2 — which stored parts are actually attachments.
 *
 * The bug this encodes: the operator’s reply to a supplier showed exactly one
 * attachment chip, and it was his Outlook signature logo. It read as "the mail
 * module swallowed my proof of payment" — measuring the raw message proved the
 * PDF was never in it, and that the one thing shown was noise.
 */
function att(over: Partial<MailAttachment> = {}): MailAttachment {
  return {
    id: 1,
    filename: "file.pdf",
    mime_type: "application/pdf",
    size_bytes: 1024,
    content_id: null,
    ...over,
  } as MailAttachment;
}

describe("isInlineReferenced", () => {
  it("is true only when the body actually uses the cid", () => {
    const logo = att({ content_id: "sig@example", mime_type: "image/png" });
    expect(isInlineReferenced(logo, '<img src="cid:sig@example">')).toBe(true);
    expect(isInlineReferenced(logo, "<p>no images here</p>")).toBe(false);
  });

  it("is false without a Content-ID, and false without a body", () => {
    expect(isInlineReferenced(att(), '<img src="cid:sig@example">')).toBe(false);
    expect(isInlineReferenced(att({ content_id: "x@y" }), null)).toBe(false);
  });
});

describe("visibleAttachments", () => {
  it("hides the signature logo and keeps the document", () => {
    const logo = att({ id: 1, filename: "image001.png", mime_type: "image/png", content_id: "logo@x" });
    const pdf = att({ id: 2, filename: "QUOTATION QU100001.PDF" });
    const shown = visibleAttachments([logo, pdf], '<p>hi</p><img src="cid:logo@x">');
    expect(shown.map((a) => a.id)).toEqual([2]);
  });

  it("keeps an image whose Content-ID the body never references", () => {
    // Some clients tag every part. One the body does not use is a real
    // attachment, and hiding it would lose a file.
    const photo = att({ id: 3, filename: "site.jpg", mime_type: "image/jpeg", content_id: "unused@x" });
    expect(visibleAttachments([photo], "<p>no images</p>").map((a) => a.id)).toEqual([3]);
  });

  it("drops zero-byte parts, which download to nothing", () => {
    const pixel = att({ id: 4, filename: "payfast-by-network.png", size_bytes: 0 });
    expect(visibleAttachments([pixel], null)).toEqual([]);
  });

  it("leaves a plain mail with a plain attachment alone", () => {
    const pdf = att({ id: 5 });
    expect(visibleAttachments([pdf], null).map((a) => a.id)).toEqual([5]);
  });
});
