/* Handing a fetched file to the browser.
 *
 * A plain link cannot carry the Bearer token, so files are fetched and then
 * opened from a blob URL. Both ways of doing that have a trap which a desktop
 * browser forgives and an iPhone does not (MOB-MAIL, 2026-12-29). */

/** iOS asks before it saves, and a viewer reads a PDF in pieces. A URL revoked
 *  right after the click has nothing behind it any more when they get to it. */
const KEEP_MS = 60_000;

export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), KEEP_MS);
}

/** Fetch a file and show it in a new tab.
 *
 *  The tab opens BEFORE the file is there. A `window.open()` after an awaited
 *  request has no tap behind it any more, and Safari blocks it as a pop-up. So
 *  a click handler calls this first, before it awaits anything itself. */
export async function openBlob(load: () => Promise<Blob>, name: string): Promise<void> {
  const tab = window.open("", "_blank");
  tab?.document.body.append("Loading…");
  try {
    const blob = await load();
    if (!tab) {
      saveBlob(blob, name);
      return;
    }
    const url = URL.createObjectURL(blob);
    tab.location.href = url;
    setTimeout(() => URL.revokeObjectURL(url), KEEP_MS);
  } catch (e) {
    tab?.close();
    throw e;
  }
}
