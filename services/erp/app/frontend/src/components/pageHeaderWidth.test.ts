/** The app header is as wide as the content area, not as wide as the page.
 *
 *  the operator, 2026-08-07: *"bei new employee, new invoice … rutscht der
 *  header-profil bereich nach links … dann hört der trennstrich unter dem
 *  header einfach vor dem rechten bildschirmrand auf."*
 *
 *  Eleven screens wrap their whole page — `PageHeader` included — in a
 *  reading-width `max-w-*` box, so the one bar that belongs to the APP took the
 *  width of the PAGE: divider stopping mid-screen, bell sliding inward,
 *  position changing per route. `PageState`'s loading branch did it too, which
 *  is why it also jumped while a screen loaded.
 *
 *  The fix is a measured width (`--main-w`, published by `Layout` off <main>)
 *  rather than eleven edits, because eleven edits fix today and the twelfth
 *  screen brings it back.
 *
 *  **What this file can and cannot prove.** There is no DOM in this suite (no
 *  jsdom, by choice — every other test here is pure logic), so it cannot
 *  measure a rendered bar; that was checked in the browser. What it holds down
 *  is the wiring, which is the part that goes missing silently: a publisher
 *  without a consumer, or a consumer without a publisher, both look fine in a
 *  diff and neither shows up until somebody opens a form screen.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const HERE = new URL(".", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const SRC = join(HERE, "..");

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) return walk(path);
    return path.endsWith(".tsx") ? [path] : [];
  });
}

describe("the app header takes its width from <main>", () => {
  it("Layout publishes --main-w and PageHeader consumes it", () => {
    const layout = readFileSync(join(SRC, "components", "Layout.tsx"), "utf8");
    const ui = readFileSync(join(SRC, "components", "ui", "index.tsx"), "utf8");

    expect(layout).toContain('setProperty("--main-w"');
    expect(layout).toContain("ResizeObserver"); // measured, not assumed
    expect(ui).toContain("var(--main-w");
    // Without max-w-none the wrapper it sits in clamps the explicit width
    // straight back, and the bug returns looking exactly as it did before.
    expect(ui).toContain("max-w-none");
  });

  it("the width is measured off a probe, never off <main> itself", () => {
    // 2026-12-11. Observing <main> made the publisher feed itself: the bar
    // lives INSIDE main, so a bar 15px too wide gave main a horizontal
    // scrollbar, which cost main 15px of HEIGHT, which re-notified the very
    // observer whose own write had caused it. Chrome answered that with
    // `ResizeObserver loop completed with undelivered notifications` on every
    // single load of /staff and /finance?tab=expenses at 1024px — and the
    // notification it skipped was the corrective one, which is how the operator ended
    // up with --main-w stuck at 744 against a clientWidth of 729.
    //
    // The probe is a zero-height child of <main>. Its width tracks main's
    // content width but cannot be changed by the bar, so the callback can no
    // longer trigger itself. Re-pointing the observer at `mainRef` undoes that
    // without changing a single rendered pixel in a diff, which is exactly why
    // it is held down here.
    const layout = readFileSync(join(SRC, "components", "Layout.tsx"), "utf8");

    expect(layout).toContain("observer.observe(probe)");
    expect(layout).not.toContain("observer.observe(el)");
  });

  it("no screen centres the box its PageHeader sits in", () => {
    // The remaining way to break this: `mx-auto` on an ancestor moves the bar's
    // LEFT edge inward, and a measured width cannot see that. Left-aligned
    // wrappers are fine and deliberately still allowed — the whole point of the
    // fix is that a page may keep its reading width without the header
    // inheriting it.
    const offenders = walk(join(SRC, "pages")).filter((file) => {
      const source = readFileSync(file, "utf8");
      return /<div className="[^"]*\bmx-auto\b[^"]*"[^>]*>\s*(?:\{[^}]*\}\s*)?<PageHeader/.test(
        source,
      );
    });
    expect(offenders).toEqual([]);
  });
});
