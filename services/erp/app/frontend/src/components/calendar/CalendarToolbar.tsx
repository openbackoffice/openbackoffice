import { useState, type ReactNode } from "react";
import Icon from "@/components/Icon";
import { TOUCH_HIT, cx } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";

/** The one toolbar every calendar on this app wears (CAL-DENSE-1, 2026-12-09).
 *
 *  Until now the aggregated widget drew its own nav row and the two
 *  react-big-calendar pages used the library's toolbar, which cannot carry a
 *  control the library does not know about — and the two-week nudge is exactly
 *  such a control. Both rbc pages now hide `rbc-toolbar` and mount this
 *  instead, so Back / Today / Next, the window title and the view switch sit
 *  in the same place and behave the same on all three screens.
 *
 *  `TOUCH_HIT` since MOB-1: the arrows are 28px pills above `md` and 36px of
 *  paint with a 44px hit area below it, where they are the control pressed most
 *  on the screen. `TOUCH_TARGET` painted the full 44 and made this bar two rows
 *  of 50 — 100px of a 844px phone, before the grid it exists to drive.
 *
 *  **ONE ROW BELOW `md` (MOB-1, Zug 4).** It wrapped because everything was in
 *  it: ‹ Today › plus the window title plus ±2w plus a three-option view
 *  switch needs about 430px and the column is 358. With 36px pills the nav
 *  group, the nudge and a truncated title fit on one line in 234px, and the
 *  VIEW SWITCH MOVES OUT — see `viewSwitch` below for why that one and not
 *  another.
 */

const NAV_BTN =
  "h-7 rounded-full text-gray-600 hover:bg-gray-100 hover:text-gray-900 transition-colors " +
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 " +
  "inline-flex items-center justify-center " + TOUCH_HIT;

export function CalendarToolbar({
  title,
  titleShort,
  onPrev,
  onNext,
  onToday,
  onNudge,
  viewSwitch,
}: {
  title: string;
  /** The same window, shorter, for the phone row — "Dec 26" where `title` says
   *  "December 2026" (the operator’s brief). Optional: without one the long title
   *  simply truncates, which is correct but reads as a defect. */
  titleShort?: string;
  onPrev: () => void;
  onNext: () => void;
  onToday: () => void;
  /** Shift the window by two weeks. Month grids only — a week view already
   *  steps by seven days, and the agenda's page is thirty. */
  onNudge?: (direction: -1 | 1) => void;
  /** The view switch (Month | Week | Agenda), right-aligned.
   *
   *  ⚠️ **RENDERED FROM `md` UP ONLY. Below `md` the PAGE has to place it,
   *  inside its filter sheet.** That is the one control in this bar that can
   *  move: everything else either steps the window (‹ › Today ±2w) or says
   *  which window you are in, and none of those can be a tap away on the screen
   *  whose whole job is moving through a calendar. The view, by contrast, is
   *  chosen once and then left alone.
   *
   *  It is a named prop rather than `children` precisely so this note has
   *  somewhere to live: `children` rendered behind an `md:` class would hide a
   *  control on a phone with nothing to say that it had, and a page that forgot
   *  to place it would lose its view switch silently. All three calendars were
   *  updated with this prop; a fourth has to decide where its switch goes. */
  viewSwitch?: ReactNode;
}) {
  return (
    // `flex-nowrap` below `md`, wrapping above it: on a phone a second row here
    // is the finding, and on a desktop a wrapped row is the correct answer to a
    // narrow window.
    // The gaps are tighter there too (MOB-MAIL): the bar was measured against a
    // 358px column, but it stands inside a card that leaves it 326, and the month
    // read "Dec…".
    <div className="flex items-center justify-between gap-x-2 md:gap-x-4 gap-y-2 max-md:flex-nowrap md:flex-wrap">
      <div className="flex items-center gap-1 md:gap-1.5 min-w-0">
        <button type="button" onClick={onPrev} className={`${NAV_BTN} w-7`} aria-label="Previous"><Icon name="back" className="h-4 w-4" /></button>
        <button type="button" onClick={onToday} className={`${NAV_BTN} px-2 md:px-3 text-sm`}>Today</button>
        <button type="button" onClick={onNext} className={`${NAV_BTN} w-7`} aria-label="Next"><Icon name="next" className="h-4 w-4" /></button>
        {/* Two spellings of one window, each shown at the width it was measured
            for — not a CSS truncation, which would cut "December 2026" to
            "Decem…" and read as a bug. */}
        <span className="text-sm font-medium text-gray-700 ml-1 truncate md:hidden">
          {titleShort ?? title}
        </span>
        <span className="text-sm font-medium text-gray-700 ml-1.5 truncate hidden md:inline">{title}</span>
      </div>
      <div className="flex items-center gap-1.5 shrink-0 md:flex-wrap">
        {onNudge && (
          // Not on a phone: two weeks further is one press of the arrow away, and
          // the four buttons left the name of the month six letters.
          <span className="hidden items-center gap-1 md:flex">
            <button
              type="button"
              onClick={() => onNudge(-1)}
              className={`${NAV_BTN} px-2 text-xs tabular-nums`}
              aria-label="Window back two weeks"
              title="Back two weeks"
            >
              −2w
            </button>
            <button
              type="button"
              onClick={() => onNudge(1)}
              className={`${NAV_BTN} px-2 text-xs tabular-nums`}
              aria-label="Window forward two weeks"
              title="Forward two weeks"
            >
              +2w
            </button>
          </span>
        )}
        {viewSwitch && <span className="hidden md:inline-flex">{viewSwitch}</span>}
      </div>
    </div>
  );
}

/** The colour key under a calendar.
 *
 *  Three units plus "blocked", or seven leave types plus holidays and
 *  reminders, is three lines of chips above a phone's grid — on the screen
 *  where the grid is already the tight thing. Below `md` it folds into a
 *  disclosure; from `md` up it is the row it always was.
 */
export function CalendarLegend({
  items,
  className,
}: {
  items: { key: string; color: string; label: string }[];
  className?: string;
}) {
  const isMobile = useIsMobile();
  const [open, setOpen] = useState(false);

  const chips = (
    <div className={cx("flex flex-wrap gap-x-3 gap-y-1 text-xs text-gray-500", className)}>
      {items.map((i) => (
        <span key={i.key} className="flex items-center gap-1">
          <span className="w-2.5 h-2.5 rounded-sm inline-block shrink-0" style={{ backgroundColor: i.color }} />
          {i.label}
        </span>
      ))}
    </div>
  );

  if (!isMobile) return chips;

  return (
    <div className="w-full">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className={`${NAV_BTN} px-3 text-xs`}
      >
        {open ? "Hide legend" : "Legend"}
      </button>
      {open && <div className="pt-2">{chips}</div>}
    </div>
  );
}
