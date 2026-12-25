import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

/** D159 — the phone always renders at 100%, whatever the account stores.
 *
 * This is the first frontend test in the repo, and it exists because of the
 * SHAPE of the rule rather than its size. It looks like an inconsistency: the
 * app has a per-user text scale (D72), and here is one screen width where the
 * setting does nothing. A later session tidying up "why does mobile ignore
 * --ui-scale?" would be reverting a decision, not removing a bug — so the
 * decision gets an assertion instead of only a comment.
 *
 * It reads the SOURCE rather than a rendered page on purpose. jsdom does not
 * evaluate media queries against a viewport, so a DOM test here would assert
 * nothing; the honest check for a CSS rule is that the CSS rule is there.
 */
const css = readFileSync(join(__dirname, "..", "index.css"), "utf8");
const appearance = readFileSync(join(__dirname, "useAppearance.ts"), "utf8");

describe("D159 — text scale is fixed at 100% on a phone", () => {
  it("pins --ui-scale to 1 below Tailwind's md breakpoint", () => {
    // 767px, not 768: it has to agree with every `md:` utility in the app, or
    // the phone LAYOUT and the phone TYPE SCALE would switch on either side of
    // a one-pixel gap.
    const rule = css.match(/@media\s*\(max-width:\s*767px\)\s*\{[^}]*\{[^}]*\}/);
    expect(rule, "the mobile --ui-scale override is missing from index.css").not.toBeNull();
    expect(rule![0]).toMatch(/--ui-scale:\s*1\b/);
    // Without !important the inline style applyAppearance writes onto <html>
    // wins, and the rule silently does nothing.
    expect(rule![0]).toMatch(/!important/);
  });

  it("keeps the rule out of the application logic", () => {
    // The stored preference must stay untouched — "eine änderung am desktop
    // soll die mobile-ansicht nicht beeinflussen" cuts both ways. If a future
    // change starts branching on width in JS there would be two sources of
    // truth for one number, which is the state this rule was written to avoid.
    expect(appearance).not.toMatch(/innerWidth|matchMedia|max-width/);
  });
});
