import { describe, expect, it } from "vitest";
import { idsFromWebUrl } from "./onedriveLinks";

/* Why this is worth a test (23-D).
 *
 * the operator’s phone test hit "OneDrive refused access to this document. Reconnect
 * OneDrive and try again." on a staff document he had already connected for.
 * Reconnecting could never have helped: the stored link was
 * `https://onedrive.live.com?cid=…&id=…`, the url of the OneDrive WEBSITE, and
 * Graph's /shares resolver only accepts SHARING urls. It answers 403, which
 * reads exactly like a permission problem.
 *
 * The recovery is that the two ids Graph actually wants were sitting in that
 * link's query string the whole time. This parse is therefore load-bearing for
 * every document stored since Session 4e, and a later tidy-up that "simplifies"
 * it back to /shares would silently restore the bug for old records only — the
 * newly picked ones would keep working, which is the worst way to fail.
 */
describe("idsFromWebUrl", () => {
  it("recovers drive and item id from a personal OneDrive web url", () => {
    expect(
      idsFromWebUrl(
        "https://onedrive.live.com?cid=0123456789ABCDEF&id=0123456789ABCDEF!s00112233445566778899aabbccddeeff",
      ),
    ).toEqual({
      driveId: "0123456789ABCDEF",
      itemId: "0123456789ABCDEF!s00112233445566778899aabbccddeeff",
    });
  });

  it("accepts `resid`, the older spelling of the same parameter", () => {
    expect(idsFromWebUrl("https://onedrive.live.com/?cid=ABC&resid=ABC!123")).toEqual({
      driveId: "ABC",
      itemId: "ABC!123",
    });
  });

  it("returns null for a sharing url, so /shares still handles it", () => {
    expect(idsFromWebUrl("https://1drv.ms/b/s!AtFm")).toBeNull();
  });

  it("returns null for a SharePoint url", () => {
    expect(
      idsFromWebUrl("https://contoso-my.sharepoint.com/:b:/g/personal/x/EaBc123"),
    ).toBeNull();
  });

  it("returns null when the host looks right but the ids are absent", () => {
    expect(idsFromWebUrl("https://onedrive.live.com/about")).toBeNull();
  });

  it("does not mistake a lookalike host for OneDrive", () => {
    expect(idsFromWebUrl("https://onedrive.live.com.evil.test/?cid=A&id=A!1")).toBeNull();
  });

  it("survives a value that is not a url at all", () => {
    expect(idsFromWebUrl("C:\\Users\\someone\\OneDrive\\file.pdf")).toBeNull();
  });
});
