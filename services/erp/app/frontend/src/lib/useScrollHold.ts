import { useCallback, useLayoutEffect, useRef } from "react";

/** Keeps the eye where it was while a list rebuilds itself underneath.
 *
 *  the operator, 2026-12-19: changing one line in an opened category moved the line
 *  to another section and the category to another place, and the screen jumped
 *  with it. So `hold` remembers where the line and its neighbours sit, and
 *  every render until `release` puts the first of them that still exists back
 *  on the same spot.
 *
 *  Elements take part by carrying `data-hold="<id>"`. */
export interface ScrollHold {
  hold: (ids: string[]) => void;
  /** Call in a layout effect of every component whose render moves things. */
  restore: () => void;
  release: () => void;
}

const find = (id: string) => document.querySelector<HTMLElement>(`[data-hold="${CSS.escape(id)}"]`);

export function useScrollHold(): ScrollHold {
  const held = useRef<{ id: string; top: number }[]>([]);
  const scroller = useRef<HTMLElement | null>(null);

  const release = useCallback(() => {
    held.current = [];
    if (!scroller.current) return;
    scroller.current.style.removeProperty("overflow-anchor");
    scroller.current.removeEventListener("wheel", release);
    scroller.current.removeEventListener("touchmove", release);
    scroller.current = null;
  }, []);

  const hold = useCallback(
    (ids: string[]) => {
      release();
      held.current = ids.flatMap((id) => {
        const el = find(id);
        return el ? [{ id, top: el.getBoundingClientRect().top }] : [];
      });
      scroller.current = document.querySelector("main");
      if (!scroller.current) return;
      // The browser's own anchoring follows a row that moves away, which is the jump.
      scroller.current.style.setProperty("overflow-anchor", "none");
      // Whoever scrolls in the meantime has decided where to look.
      scroller.current.addEventListener("wheel", release, { passive: true });
      scroller.current.addEventListener("touchmove", release, { passive: true });
    },
    [release],
  );

  const restore = useCallback(() => {
    if (!scroller.current) return;
    for (const { id, top } of held.current) {
      const el = find(id);
      if (!el) continue;
      const moved = el.getBoundingClientRect().top - top;
      if (Math.abs(moved) > 1) scroller.current.scrollTop += moved;
      return;
    }
  }, []);

  useLayoutEffect(() => release, [release]);
  return { hold, restore, release };
}
