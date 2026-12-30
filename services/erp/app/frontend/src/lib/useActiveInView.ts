import { useLayoutEffect, useRef } from "react";

/** For a strip of tabs that scrolls sideways: keeps the active one on screen.
 *
 *  Every page draws its strip from the start again, and on a phone the tab you
 *  are on was often beyond the right edge (MOB-MAIL, 2026-12-29: 9 of the 12
 *  Rentals tabs). A nav that does not show where you are is only half a nav.
 *
 *  Sets `scrollLeft` itself, because `scrollIntoView` moves every scrolling
 *  ancestor too and would drag the page along.
 *
 *  `current` names what is active AND which tabs there are: a tab that appears
 *  later (a permission, a count) moves the others. */
export function useActiveInView<T extends HTMLElement>(current: string) {
  const strip = useRef<T | null>(null);
  useLayoutEffect(() => {
    const el = strip.current;
    if (!el) return;
    const show = () => {
      const active = el.querySelector('[aria-current="page"], [aria-selected="true"]');
      if (!active || el.scrollWidth <= el.clientWidth) return;
      const box = el.getBoundingClientRect();
      const item = active.getBoundingClientRect();
      el.scrollLeft += item.left + item.width / 2 - (box.left + box.width / 2);
    };
    show();
    // The web font swaps in after the first paint and makes the tabs wider. Only
    // until somebody moves the strip: from then on its position is theirs.
    const observer = new ResizeObserver(show);
    for (const tab of el.children) observer.observe(tab);
    const stop = () => observer.disconnect();
    el.addEventListener("pointerdown", stop, { once: true });
    el.addEventListener("wheel", stop, { once: true, passive: true });
    return () => {
      stop();
      el.removeEventListener("pointerdown", stop);
      el.removeEventListener("wheel", stop);
    };
  }, [current]);
  return strip;
}
