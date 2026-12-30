import { useEffect, useRef, useState, type RefObject } from "react";

/** How far to pull before letting go refreshes, in pixels on the screen. */
const FAR = 64;

/** Pull a list down to fetch what is new, as in every mail app.
 *
 *  `inside` is any element in the list; the page's own scroller is what gets
 *  pulled. The gesture only exists while the page stands at its very top, and only
 *  there does it hold the browser back, so scrolling itself stays native.
 *
 *  Returns how far the list is pulled right now (0 to 1 and a little over). */
export function usePullToRefresh(
  inside: RefObject<HTMLElement>,
  active: boolean,
  onRefresh: () => void,
): number {
  const [pull, setPull] = useState(0);
  const refresh = useRef(onRefresh);
  refresh.current = onRefresh;

  useEffect(() => {
    const scroller = inside.current?.closest("main");
    if (!active || !scroller) return;
    let from: { x: number; y: number } | null = null;
    let by = 0;

    const onMove = (e: TouchEvent) => {
      if (!from) return;
      const dx = e.touches[0].clientX - from.x;
      const dy = e.touches[0].clientY - from.y;
      if (by === 0 && (dy < 8 || Math.abs(dx) > dy)) {
        // Upwards or sideways: this finger wants something else.
        if (dy < -4 || Math.abs(dx) > 12) stop();
        return;
      }
      if (e.cancelable) e.preventDefault();
      by = Math.max(0, dy) * 0.5;
      setPull(Math.min(by / FAR, 1.4));
    };
    const stop = () => {
      from = null;
      by = 0;
      setPull(0);
      scroller.removeEventListener("touchmove", onMove);
    };
    const onStart = (e: TouchEvent) => {
      if (scroller.scrollTop > 0 || e.touches.length > 1) return;
      from = { x: e.touches[0].clientX, y: e.touches[0].clientY };
      // Not passive, because it has to hold the rubber band back. Added for this
      // one finger only: a permanent one would make every scroll wait for it.
      scroller.addEventListener("touchmove", onMove, { passive: false });
    };
    const onEnd = () => {
      const far = by >= FAR;
      stop();
      if (far) refresh.current();
    };

    scroller.addEventListener("touchstart", onStart, { passive: true });
    scroller.addEventListener("touchend", onEnd);
    scroller.addEventListener("touchcancel", stop);
    return () => {
      stop();
      scroller.removeEventListener("touchstart", onStart);
      scroller.removeEventListener("touchend", onEnd);
      scroller.removeEventListener("touchcancel", stop);
    };
  }, [inside, active]);

  return pull;
}
