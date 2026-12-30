import { useEffect, useState } from "react";

export interface ViewportBox {
  top: number;
  height: number;
}

function read(): ViewportBox | null {
  const vv = window.visualViewport;
  // Pinch-zoomed, the visual viewport is a magnifying glass over part of the
  // page. Following it would shrink the layout under the reader's fingers.
  if (!vv || vv.scale > 1.01) return null;
  return { top: vv.offsetTop, height: vv.height };
}

/** The part of the screen the on-screen keyboard leaves free.
 *
 *  iOS does not shrink the page when the keyboard opens: `100vh`, `100dvh` and
 *  `fixed inset-0` all still reach under it, and Safari pans the page to keep
 *  the caret in view. A full-screen editor therefore has to follow
 *  `visualViewport` itself, or its own header scrolls off the top, which is
 *  what "you cannot get out of it" looks like from the outside.
 *
 *  Null while there is nothing to follow; the caller falls back to `inset-0`. */
export function useVisualViewport(active: boolean): ViewportBox | null {
  const [box, setBox] = useState<ViewportBox | null>(() => (active ? read() : null));

  useEffect(() => {
    const vv = window.visualViewport;
    if (!active || !vv) return;
    const onChange = () =>
      setBox((prev) => {
        const next = read();
        return next && prev && next.top === prev.top && next.height === prev.height ? prev : next;
      });
    onChange();
    vv.addEventListener("resize", onChange);
    vv.addEventListener("scroll", onChange);
    return () => {
      vv.removeEventListener("resize", onChange);
      vv.removeEventListener("scroll", onChange);
    };
  }, [active]);

  return active ? box : null;
}
