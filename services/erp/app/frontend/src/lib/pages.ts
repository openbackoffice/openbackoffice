import { lazy, type ComponentType } from "react";
import { matchPath } from "react-router-dom";

/** Every screen is a file of its own (MOB-MAIL).
 *
 *  Until then the whole app was one file of 2.6 MB, and a phone had to fetch,
 *  parse and run all of it before the first mail showed up. Now a visit loads the
 *  shell and the screen it asks for, and the rest follows while nobody is
 *  waiting, so moving around later needs no network at all. */
type Load = () => Promise<{ default: ComponentType }>;

const pages: { path: string; load: Load; follows: boolean }[] = [];

function register(path: string, load: Load, follows: boolean) {
  pages.push({ path, load, follows });
  return lazy(load);
}

/** A screen of the app. */
export const page = (path: string, load: Load) => register(path, load, true);

/** One that is only ever opened by its own address, so nobody else pays for it. */
export const apart = (path: string, load: Load) => register(path, load, false);

/** The screen of the address being opened, started before anything else is known. */
export function preloadPage(pathname: string): void {
  const wildcards = (path: string) => path.split(":").length;
  const [match] = pages
    .filter((p) => matchPath(p.path, pathname))
    // "/rentals/calendar" is the calendar, not the property called "calendar".
    .sort((a, b) => wildcards(a.path) - wildcards(b.path));
  void match?.load().catch(() => undefined);
}

/** All other screens, one after the other, once the first one stands. Not for
 *  somebody who asked the device to save data. */
export async function preloadPages(): Promise<void> {
  if ((navigator as { connection?: { saveData?: boolean } }).connection?.saveData) return;
  for (const { load } of pages.filter((p) => p.follows)) {
    await new Promise((resolve) => setTimeout(resolve, 50));
    // One that fails is loaded when it is opened, and says so there.
    await load().catch(() => undefined);
  }
}

const RELOADED_AT = "bf2.reloaded-for-new-version";

/** A tab that was open during an update asks for files that are gone. Loading the
 *  page again gives it the new ones. Once: if that does not help, the page's own
 *  error message is the honest answer, not a loop. */
export function reloadAfterUpdate(): void {
  window.addEventListener("vite:preloadError", (event) => {
    if (!navigator.onLine) return;
    const last = Number(sessionStorage.getItem(RELOADED_AT) ?? 0);
    if (Date.now() - last < 60_000) return;
    sessionStorage.setItem(RELOADED_AT, String(Date.now()));
    event.preventDefault();
    window.location.reload();
  });
}
