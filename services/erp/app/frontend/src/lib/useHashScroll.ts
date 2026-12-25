import { useEffect } from "react";
import { useLocation } from "react-router-dom";

/**
 * Scroll to the element named by the URL hash, and keep it there while the page
 * finishes loading.
 *
 * The browser's own hash handling is useless here for two reasons: a
 * client-side route change never triggers it at all, and on a full reload the
 * target is not in the DOM yet while its data is still being fetched.
 *
 * The subtler problem, and the reason this is a loop rather than one call:
 * a detail page arrives in pieces. When the first `ready` render lands, the
 * page can still be SHORTER than the viewport, so scrolling does nothing at
 * all — scrollTop stays 0 because there is nowhere to go. The sections above
 * the target (guest communication, meters, the checklist's own items) then
 * resolve one by one and push it below the fold, and the visitor is looking at
 * the top of the page wondering why the link ignored them. So: re-scroll
 * whenever the target's position changes, until it stops moving or the budget
 * runs out.
 *
 * Added 2026-07-25 for the calendar's booking entries, which link straight to
 * `#checklist` on a stay instead of dumping you on the rentals list.
 */

/** Give up after this long — a page still reflowing by then has a real problem. */
const SETTLE_BUDGET_MS = 2000;
/** Stop once the target has held the same position for this many frames. */
const STABLE_FRAMES = 3;

export function useHashScroll(ready: boolean) {
  const { hash } = useLocation();

  useEffect(() => {
    if (!ready || !hash) return;
    const id = hash.slice(1);
    const deadline = performance.now() + SETTLE_BUDGET_MS;
    let stable = 0;
    let lastTop: number | null = null;
    let frame = 0;

    // "auto", not "smooth": this runs repeatedly while the page settles, and
    // stacked smooth animations fight each other into visible jitter.
    const tick = () => {
      const el = document.getElementById(id);
      if (el) {
        const top = Math.round(el.getBoundingClientRect().top);
        if (lastTop !== null && top === lastTop) {
          stable += 1;
        } else {
          stable = 0;
          el.scrollIntoView({ behavior: "auto", block: "start" });
        }
        lastTop = Math.round(el.getBoundingClientRect().top);
      }
      if (stable < STABLE_FRAMES && performance.now() < deadline) {
        frame = requestAnimationFrame(tick);
      }
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [ready, hash]);
}
