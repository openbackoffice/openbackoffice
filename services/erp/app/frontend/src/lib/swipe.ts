/** What a sideways drag on a row means. Pure, so the numbers can be tested. */

/** A drag that starts this close to the left edge belongs to the phone: on iOS it
 *  is the way back. */
export const EDGE = 24;
/** Movement before a drag counts as one. Below it a tap may still wobble. */
const SLOP = 10;

export type Drag = "undecided" | "swipe" | "scroll";

/** Sideways or up and down? A list has to keep scrolling under a finger that
 *  moves mostly downwards, so sideways has to be clearly sideways. */
export function classifyDrag(dx: number, dy: number): Drag {
  const x = Math.abs(dx);
  const y = Math.abs(dy);
  if (x < SLOP && y < SLOP) return "undecided";
  return x > y * 1.4 ? "swipe" : "scroll";
}

/** Far enough to mean it: a third of the row, but never more than a thumb moves
 *  comfortably. A quick flick counts sooner than a slow pull. */
export function swipeCommits(dx: number, width: number, speed: number): boolean {
  const far = Math.abs(dx);
  return far > Math.min(width * 0.33, 130) || (far > 48 && Math.abs(speed) > 0.6);
}
