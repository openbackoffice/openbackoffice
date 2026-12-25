import { describe, expect, it } from "vitest";
import { isDocumentUrl, mailRef } from "./invoiceFormat";

/* `external_ref` carries THREE shapes in one column, and the whole reason to
 * test the parsing is that each one renders differently and getting it wrong
 * fails quietly:
 *
 *   · a OneDrive web link (a person picked or pasted it)  → anchor
 *   · an rclone path from the folder watcher              → plain text
 *   · `mail:<id>/<filename>` from a mail attachment (FB5) → in-app Link
 *
 * The failure mode being guarded against is a dead anchor: a path rendered as
 * a link looks completely normal until someone clicks it. `mailRef` has the
 * inverse risk — a real pointer rendered as text strands the reader on a draft
 * with no way back to the message it came from.
 */
describe("mailRef", () => {
  it("reads the mail id and the filename back out", () => {
    expect(mailRef("mail:42/Invoice 4471.pdf")).toEqual({
      mailId: 42,
      filename: "Invoice 4471.pdf",
    });
  });

  it("keeps the rest of the filename when it contains slashes or spaces", () => {
    // The backend stores the attachment's own name, which is sender-supplied.
    expect(mailRef("mail:7/scans/July/inv 12.pdf")?.filename).toBe("scans/July/inv 12.pdf");
  });

  it("returns null for an rclone folder path", () => {
    expect(mailRef("onedrive:Company Documents/Umber/inv.pdf")).toBeNull();
  });

  it("returns null for a OneDrive web link", () => {
    expect(mailRef("https://onedrive.live.com/?cid=A&id=A!1")).toBeNull();
  });

  it("returns null for null, empty and a bare scheme with no filename", () => {
    expect(mailRef(null)).toBeNull();
    expect(mailRef("")).toBeNull();
    expect(mailRef("mail:42/")).toBeNull();
    expect(mailRef("mail:abc/x.pdf")).toBeNull();
  });
});

describe("isDocumentUrl and mailRef never both claim one value", () => {
  it("a mail ref is not a browser url", () => {
    // If both were true the invoice page would render two links for one
    // document, one of which goes nowhere.
    expect(isDocumentUrl("mail:42/Invoice.pdf")).toBe(false);
  });

  it("a web link is not a mail ref", () => {
    expect(mailRef("https://1drv.ms/b/s!AtFm")).toBeNull();
    expect(isDocumentUrl("https://1drv.ms/b/s!AtFm")).toBe(true);
  });
});
