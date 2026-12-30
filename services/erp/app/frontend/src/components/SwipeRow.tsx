import { useRef, type PointerEvent, type ReactNode } from "react";
import Icon, { type IconName } from "@/components/Icon";
import { cx } from "@/components/ui";
import { classifyDrag, EDGE, swipeCommits, type Drag } from "@/lib/swipe";

export interface SwipeAction {
  label: string;
  icon: IconName;
  onSwipe: () => void;
  /** The row leaves the list, so it slides out instead of springing back. */
  removes?: boolean;
}

/** A list row that can be pushed aside with a thumb: to the left for one action,
 *  to the right for another.
 *
 *  It is a shortcut and never the only way. Everything behind a swipe also exists
 *  as a button on the opened record, because nothing on the screen announces it
 *  and a mouse, a keyboard and a screen reader cannot do it.
 *
 *  The finger moves the DOM node directly. A state update per frame re-renders
 *  the row sixty times a second, and on an old phone that is visible. */
export default function SwipeRow({
  left,
  right,
  className,
  children,
}: {
  /** Finger to the left. */
  left?: SwipeAction;
  /** Finger to the right. */
  right?: SwipeAction;
  className?: string;
  children: ReactNode;
}) {
  const front = useRef<HTMLDivElement | null>(null);
  const back = useRef<HTMLDivElement | null>(null);
  const drag = useRef<{ x: number; y: number; at: number; kind: Drag } | null>(null);
  const swallowClick = useRef(false);

  function place(dx: number, animate: boolean) {
    const el = front.current;
    const under = back.current;
    if (!el || !under) return;
    el.style.transition = animate ? "transform 0.18s ease-out" : "none";
    el.style.transform = dx ? `translateX(${dx}px)` : "";
    under.dataset.side = dx < 0 ? "left" : dx > 0 ? "right" : "";
    under.dataset.commits = String(swipeCommits(dx, el.offsetWidth, 0));
  }

  function onPointerDown(e: PointerEvent) {
    swallowClick.current = false;
    if (e.pointerType === "mouse" || e.clientX < EDGE) return;
    drag.current = { x: e.clientX, y: e.clientY, at: e.timeStamp, kind: "undecided" };
  }

  function onPointerMove(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    if (d.kind === "undecided") {
      d.kind = classifyDrag(dx, e.clientY - d.y);
      if (d.kind === "swipe") {
        e.currentTarget.setPointerCapture(e.pointerId);
        swallowClick.current = true;
      }
    }
    if (d.kind === "scroll") {
      drag.current = null;
      return;
    }
    if (d.kind !== "swipe") return;
    // Towards a side without an action the row gives a little and no more.
    place((dx < 0 ? left : right) ? dx : dx * 0.15, false);
  }

  function onPointerUp(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    drag.current = null;
    if (!d || d.kind !== "swipe") return;
    const dx = e.clientX - d.x;
    const action = dx < 0 ? left : right;
    const width = e.currentTarget.offsetWidth;
    const speed = dx / Math.max(1, e.timeStamp - d.at);
    if (!action || !swipeCommits(dx, width, speed)) {
      place(0, true);
      return;
    }
    if (!action.removes) {
      place(0, true);
      action.onSwipe();
      return;
    }
    place(Math.sign(dx) * width, true);
    window.setTimeout(() => {
      action.onSwipe();
      // Still here if the action was refused; then it has to be visible again.
      window.setTimeout(() => place(0, false), 50);
    }, 160);
  }

  return (
    <div className={cx("relative overflow-hidden", className)}>
      <div
        ref={back}
        aria-hidden
        className="group/swipe absolute inset-0 flex items-stretch justify-between"
      >
        {right && (
          <span className="invisible flex flex-1 items-center gap-2 bg-accent-50 pl-5 text-sm font-medium text-accent-700 opacity-70 group-data-[commits=true]/swipe:opacity-100 group-data-[side=right]/swipe:visible">
            <Icon name={right.icon} className="h-5 w-5" />
            {right.label}
          </span>
        )}
        {left && (
          <span className="invisible ml-auto flex flex-1 items-center justify-end gap-2 bg-red-50 pr-5 text-sm font-medium text-red-700 opacity-70 group-data-[commits=true]/swipe:opacity-100 group-data-[side=left]/swipe:visible">
            {left.label}
            <Icon name={left.icon} className="h-5 w-5" />
          </span>
        )}
      </div>
      <div
        ref={front}
        className="relative touch-pan-y bg-surface"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => {
          drag.current = null;
          place(0, true);
        }}
        onClickCapture={(e) => {
          if (!swallowClick.current) return;
          swallowClick.current = false;
          e.preventDefault();
          e.stopPropagation();
        }}
      >
        {children}
      </div>
    </div>
  );
}
