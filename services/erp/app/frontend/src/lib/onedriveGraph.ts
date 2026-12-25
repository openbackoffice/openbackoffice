import {
  acquireGraphToken,
  OneDriveConsentRequiredError,
  OneDriveNotConnectedError,
} from "@/lib/onedrivePicker";
import { idsFromWebUrl } from "@/lib/onedriveLinks";

// Fetching a document out of OneDrive so it can be scanned (Session 15).
//
// The download happens HERE, in the browser, not in the backend — decision
// 2026-07-28. The reason is a platform limit, not a preference: the workspace is
// a personal Microsoft account, and Microsoft offers no app-only Graph access for
// consumer OneDrive. Any server-side fetch would therefore need a user token
// anyway, so the token stays where it already lives. The backend receives plain
// bytes and never holds a Microsoft credential.
//
// Two ways in, because a link can reach us two ways:
//   - just picked  → drive id + item id, addressed directly. Always works.
//   - already saved in external_ref → only a URL, resolved through /shares.
//     Microsoft accepts sharing URLs and most OneDrive web URLs there; a link
//     that was pasted by hand from somewhere else may not resolve, which is why
//     the failure below names that possibility instead of just saying "error".

const GRAPH = "https://graph.microsoft.com/v1.0";

/** Documents this size are already unusual for an invoice; past it the scan
 *  would be refused by the backend anyway, so fail before the download. */
const MAX_FETCH_BYTES = 20 * 1024 * 1024;

export class OneDriveFetchError extends Error {}

export interface FetchedDocument {
  blob: Blob;
  name: string;
}

/** base64url of the UTF-8 URL, the encoding Graph's /shares endpoint expects.
 *  btoa alone throws on any non-ASCII character, and OneDrive links carry
 *  folder names — "Rechnungen Jänner" is a realistic path here. */
function encodeShareUrl(url: string): string {
  const utf8 = new TextEncoder().encode(url);
  let binary = "";
  utf8.forEach((byte) => {
    binary += String.fromCharCode(byte);
  });
  const b64 = btoa(binary).replace(/=+$/, "").replace(/\//g, "_").replace(/\+/g, "-");
  return `u!${b64}`;
}

async function graphGet(path: string, token: string, viaShares: boolean): Promise<Response> {
  const response = await fetch(`${GRAPH}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.ok) {
    if (response.status === 404) {
      throw new OneDriveFetchError(
        "This document could not be found in OneDrive. The link may point somewhere else, " +
          "or the file was moved or renamed.",
      );
    }
    if (response.status === 403) {
      // 23-D, from the operator’s phone test: this said "Reconnect OneDrive and try
      // again", and reconnecting could not possibly have helped. The link on his
      // staff record was a onedrive.live.com WEB-CLIENT url, and /shares only
      // resolves SHARING urls — Graph answers 403, which reads exactly like a
      // permission problem and is not one. Naming the two cases apart is the
      // difference between a fix and a loop.
      throw new OneDriveFetchError(
        viaShares
          ? "OneDrive would not open this link. It is a link to the OneDrive website " +
            "rather than a share, so it cannot be resolved directly. Use “Pick from " +
            "OneDrive” to store the file again and the link will work."
          : "OneDrive refused access to this document. Reconnect OneDrive and try again.",
      );
    }
    throw new OneDriveFetchError(`OneDrive returned ${response.status} while reading the document.`);
  }
  return response;
}


/**
 * Download a OneDrive document. Pass driveId/itemId when the file was just
 * picked; otherwise the saved link is resolved through /shares.
 *
 * Throws OneDriveNotConnectedError when there is no Microsoft session — the
 * caller turns that into "connect first" rather than an error toast.
 */
export async function fetchOneDriveDocument(source: {
  url: string;
  name?: string;
  driveId?: string;
  itemId?: string;
}): Promise<FetchedDocument> {
  const token = await acquireGraphToken();

  // Three ways in, best first: ids handed over by the picker, ids recovered from
  // a stored web url, and only then the /shares resolver.
  const ids =
    source.driveId && source.itemId
      ? { driveId: source.driveId, itemId: source.itemId }
      : idsFromWebUrl(source.url);
  const viaShares = ids === null;
  const base = ids
    ? `/drives/${encodeURIComponent(ids.driveId)}/items/${encodeURIComponent(ids.itemId)}`
    : `/shares/${encodeShareUrl(source.url)}/driveItem`;

  // Metadata first: it carries the real filename, which decides how the backend
  // reads the bytes (a PDF gets rasterised, an image does not). A link's last
  // path segment is not reliable enough for that.
  const metaResponse = await graphGet(base, token, viaShares);
  const meta = (await metaResponse.json()) as {
    name?: string;
    size?: number;
    folder?: unknown;
  };
  if (meta.folder) {
    throw new OneDriveFetchError("That link points to a folder. Pick the invoice document itself.");
  }
  if (typeof meta.size === "number" && meta.size > MAX_FETCH_BYTES) {
    throw new OneDriveFetchError(
      `This document is larger than ${MAX_FETCH_BYTES / (1024 * 1024)} MB.`,
    );
  }

  const contentResponse = await graphGet(`${base}/content`, token, viaShares);
  const blob = await contentResponse.blob();
  return { blob, name: meta.name || source.name || "document" };
}

export { OneDriveConsentRequiredError, OneDriveNotConnectedError };

/**
 * Open a stored OneDrive link in a new tab, without going through the OneDrive
 * website. On the list since Session 4e; the web UI takes several seconds to
 * build a shell around a file you already picked.
 *
 * The bytes come from the same Graph call the invoice scanner has used since
 * Session 15, so this is a button on an existing road, not a new integration.
 * The browser then decides what to do with them — PDFs and images render, a
 * spreadsheet downloads — which is why this is a TAB and not a modal with an
 * `iframe` (the operator’s choice at the 23-C scope sync): a modal would work for two
 * file types and quietly fail for every other.
 *
 * ⚠️ `openWindow` is the caller's, and it must be opened SYNCHRONOUSLY inside
 * the click handler, before this function is awaited. A `window.open()` after
 * an awaited fetch has no user gesture behind it and browsers block it — the
 * same class of mistake as Session 4e's four popup attempts, one layer down.
 * Passing the window in rather than opening it here is what forces the caller
 * to get that order right.
 *
 * Returns the object URL so the caller can revoke it; revoking immediately
 * breaks a PDF viewer that fetches byte ranges lazily.
 */
export async function openOneDriveDocument(
  source: { url: string; name?: string; driveId?: string; itemId?: string },
  openWindow: Window | null,
): Promise<{ objectUrl: string; name: string; downloaded: boolean }> {
  const doc = await fetchOneDriveDocument(source);
  const objectUrl = URL.createObjectURL(doc.blob);
  if (openWindow) {
    openWindow.location.href = objectUrl;
    return { objectUrl, name: doc.name, downloaded: false };
  }
  // Popups blocked. Not worth an error — hand the file over the way a download
  // link would, which needs no permission at all.
  const a = document.createElement("a");
  a.href = objectUrl;
  a.download = doc.name;
  a.click();
  return { objectUrl, name: doc.name, downloaded: true };
}

/**
 * Turn a picked OneDrive FOLDER into the path an rclone remote addresses it by.
 *
 * The intake watcher does not read OneDrive itself — a host-side rclone timer
 * mirrors the folder and the backend reads files (D120). rclone therefore needs
 * a path relative to the drive root, which the picker does not hand out: it
 * returns a webUrl and ids. Graph does, in `parentReference.path`, shaped like
 * `/drive/root:/Project OpenBackoffice/tenant B Pty Ltd/Accounting/Creditors`.
 *
 * This exists because typing that path by hand does not work and cannot be made
 * to work: the operator entered the Windows Explorer form
 * (`OneDrive\Project OpenBackoffice\...`), which is a perfectly reasonable thing
 * to enter and addresses nothing rclone understands. A picker removes the class
 * of error rather than validating it away.
 */
export async function resolveOneDriveFolderPath(source: {
  url: string;
  driveId?: string;
  itemId?: string;
}): Promise<{ path: string; name: string }> {
  const token = await acquireGraphToken();
  const ids =
    source.driveId && source.itemId
      ? { driveId: source.driveId, itemId: source.itemId }
      : idsFromWebUrl(source.url);
  const viaShares = ids === null;
  const base = ids
    ? `/drives/${encodeURIComponent(ids.driveId)}/items/${encodeURIComponent(ids.itemId)}`
    : `/shares/${encodeShareUrl(source.url)}/driveItem`;

  const response = await graphGet(base, token, viaShares);
  const meta = (await response.json()) as {
    name?: string;
    folder?: unknown;
    parentReference?: { path?: string };
  };
  if (!meta.folder) {
    throw new OneDriveFetchError("That is a file. Pick the folder the invoices are dropped into.");
  }

  // `/drive/root:` prefixes the path; everything after it is what rclone wants.
  // A folder sitting directly at the root has `path: "/drive/root:"` and no
  // trailing segment, which is why the join below tolerates an empty parent.
  const raw = meta.parentReference?.path ?? "";
  const marker = raw.indexOf("root:");
  const parent = marker === -1 ? "" : raw.slice(marker + "root:".length);
  const segments = [...parent.split("/"), meta.name ?? ""]
    .map((s) => decodeURIComponent(s).trim())
    .filter(Boolean);
  if (!segments.length) {
    throw new OneDriveFetchError("This folder's location could not be read from OneDrive.");
  }
  return { path: segments.join("/"), name: meta.name ?? segments[segments.length - 1] };
}
