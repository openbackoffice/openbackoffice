import type { Tag } from "@/lib/types";
import { readableOn } from "@/lib/readableOn";
import { cx } from "@/components/ui";

/** Tag colours are picked by users, so neither a fixed white nor a fixed black
 *  label is safe — a pale tag with white text is unreadable, a dark one with
 *  black text likewise. The foreground is derived from the fill instead. */

/** Mirrors `DEFAULT_TAG_COLOR` in the backend's tags module. It was `#6b7280`,
 *  which capped at 4.43:1 with whichever ink `readableOn` picked — a mid grey
 *  is equally far from black and from white, so no ink can rescue it. Two
 *  steps darker reaches 6.93:1. */
const TAG_FALLBACK = "#4b5563";

export default function TagBadge({ tag }: { tag: Tag }) {
  const bg = tag.color ?? TAG_FALLBACK;
  return (
    <span
      className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium"
      style={{ backgroundColor: bg, color: readableOn(bg) }}
    >
      {tag.name}
    </span>
  );
}

/** The same tag as a toggle, for the tag picker on a contact's edit form.
 *
 *  This replaces two hand-written copies that each carried the same defect
 *  (measured 2026-07-26, packages b/c): the UNSELECTED state painted the tag
 *  colour straight onto the dark surface as TEXT, landing between 3.05:1 and
 *  3.66:1 — under AA — and then dimmed it further with `opacity-35`. The
 *  SELECTED state was `color: "white"` on the fill, which is the exact
 *  anti-pattern 14-A removed from the calendar.
 *
 *  The fix is not a better colour, it is a different job for the colour. A
 *  user-chosen mid-tone can never be guaranteed as text on dark, so the label
 *  stops being the tag colour: unselected, the row is a normal neutral chip and
 *  the colour survives as a dot, which is a graphical mark and not held to the
 *  4.5:1 text floor. Selected, the colour fills the chip and `readableOn`
 *  derives the ink, exactly like `TagBadge` above — which is why the picked
 *  state already looks like the badge it will become. */
export function TagToggle({
  tag,
  active,
  onToggle,
  disabled,
}: {
  tag: Tag;
  active: boolean;
  onToggle: () => void;
  disabled?: boolean;
}) {
  const color = tag.color ?? TAG_FALLBACK;
  return (
    <button
      type="button"
      aria-pressed={active}
      disabled={disabled}
      onClick={onToggle}
      title={active ? `Remove tag ${tag.name}` : `Add tag ${tag.name}`}
      className={cx(
        "inline-flex items-center gap-1.5 h-7 px-2.5 rounded-full border text-xs font-medium",
        "transition-colors disabled:opacity-40 disabled:pointer-events-none",
        "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-500",
        active ? "border-transparent" : "bg-card-raised text-gray-500 border-border hover:text-gray-900",
      )}
      style={active ? { backgroundColor: color, color: readableOn(color) } : undefined}
    >
      {!active && (
        <span
          aria-hidden
          className="w-2 h-2 rounded-full flex-shrink-0"
          style={{ backgroundColor: color }}
        />
      )}
      {tag.name}
    </button>
  );
}
