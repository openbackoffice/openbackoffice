/* Pure parsing of stored OneDrive links. No imports, no `window` — which is the
 * whole reason it is its own file: `onedrivePicker` touches `window` and
 * `localStorage` at module scope, so anything importing it needs a DOM. A pure
 * helper that must be tested belongs beside the thing it parses, not behind a
 * browser. (The backend did the same with `services/name_matching.py` in
 * Session 15.)
 */

export interface OneDriveItemIds {
  driveId: string;
  itemId: string;
}

/** Pull the drive and item ids out of a OneDrive WEB url, when it carries them.
 *
 *  `https://onedrive.live.com?cid=E9A2…&id=E9A2…!s7057…` is what a personal
 *  account's `webUrl` looks like, and it is what has been stored in
 *  `external_url` since Session 4e. Graph's `/shares` resolver refuses it — it
 *  takes SHARING urls — and answers 403, which reads exactly like a permission
 *  problem and is not one. the operator hit that on his phone in 23-D, on a document
 *  he had just connected OneDrive for.
 *
 *  The recovery costs nothing: the two ids `/drives/{id}/items/{id}` wants were
 *  in the query string the whole time, and that route always works. So old
 *  records need neither re-picking nor a migration.
 *
 *  Returns null for any other shape, and the caller falls back to `/shares`. */
export function idsFromWebUrl(url: string): OneDriveItemIds | null {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  // Anchored on both sides: `onedrive.live.com.evil.test` must not match.
  if (!/^(.+\.)?(onedrive|skydrive)\.live\.com$/i.test(parsed.hostname)) return null;
  const cid = parsed.searchParams.get("cid");
  // `resid` is the older spelling of the same parameter.
  const itemId = parsed.searchParams.get("id") ?? parsed.searchParams.get("resid");
  if (!cid || !itemId) return null;
  return { driveId: cid, itemId };
}
