import { useEffect, useState } from "react";

/** Tailwind's `md` breakpoint, as a media query the code can ask about.
 *
 *  Kept in sync with `screens.md` by hand, deliberately: importing the Tailwind
 *  config into the bundle to read one number costs more than this comment. If
 *  the breakpoint ever moves, both belong in the same commit. */
export const MOBILE_QUERY = "(max-width: 767px)";

/** True while the viewport is below `md`.
 *
 *  Session 23-A needs it for one thing that CSS alone cannot express: the
 *  sidebar is a permanent landmark from md up and a modal drawer below it, and
 *  those are different ROLES, not different styles. A drawer with a scrim that
 *  makes everything behind it inert is a dialog; saying so is what tells a
 *  screen reader to trap focus in it — and, as it happens, what tells the
 *  screen audit that a control behind it is covered on purpose rather than by
 *  accident (measurement trap 8).
 *
 *  Reads the query during the first render rather than in an effect, so a phone
 *  never paints one frame of the desktop layout first. */
export function useIsMobile(): boolean {
  return useMediaQuery(MOBILE_QUERY);
}

/** Whether the device's main pointer is a finger rather than a mouse.
 *
 *  A SEPARATE QUESTION FROM `useIsMobile`, and the difference is the point.
 *  Width answers "how much room is there"; this answers "what is this thing".
 *  A `capture="environment"` file input opens the camera on a phone and opens
 *  the file picker on a laptop, and the browser decides that from the device —
 *  so a label that promises a camera has to be driven by the device too.
 *
 *  the operator, 2026-12-11, having noticed the picker open on his PC: "aber dann
 *  müsste es doch auf desktop 'pick receipt' heissen".
 *
 *  Not the viewport: a laptop window dragged narrow is still a laptop with no
 *  camera pointed at a till slip, and it would otherwise start offering to
 *  photograph one. A touchscreen laptop reports its mouse as the PRIMARY
 *  pointer, so `coarse` stays false there, which is the answer we want —
 *  somebody at a keyboard reaches for a file. Tablets report coarse and do
 *  have a usable camera.
 */
export const COARSE_POINTER_QUERY = "(pointer: coarse)";

export function useIsTouchDevice(): boolean {
  return useMediaQuery(COARSE_POINTER_QUERY);
}

/** One media query as a piece of state. Read during the first render rather
 *  than in an effect, so a phone never paints one frame of the desktop layout
 *  first. */
function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(
    () => typeof window !== "undefined" && window.matchMedia(query).matches,
  );

  useEffect(() => {
    const mq = window.matchMedia(query);
    const onChange = (e: MediaQueryListEvent) => setMatches(e.matches);
    mq.addEventListener("change", onChange);
    // Re-read on mount: between the initial state and this effect the window
    // may already have been resized (dev tooling does exactly that).
    setMatches(mq.matches);
    return () => mq.removeEventListener("change", onChange);
  }, [query]);

  return matches;
}
