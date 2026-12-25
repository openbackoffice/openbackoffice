import { NavLink } from "react-router-dom";
import { TOUCH_HIT, cx } from "@/components/ui";

export type ModuleNavLink = {
  to: string;
  label: string;
  /** Exact match only — for a section root that would otherwise stay active on
   *  every child route below it. */
  end?: boolean;
  /** A count worth interrupting for. Zero and undefined both render nothing. */
  badge?: number;
};

/** The sub-navigation inside a module: Staff, Rentals, POS, Settings.
 *
 *  It existed four times before 23-B, and one of the copies said so in a
 *  comment ("Same fixed-height pill nav as Staff and Rentals"). They had
 *  already drifted: two carried `overflow-x-auto` and two did not, so the same
 *  row of tabs wrapped on one screen and scrolled on another.
 *
 *  It is not `Segmented`, and the difference is not cosmetic: these are LINKS,
 *  so they belong in the router's hands — a real href you can middle-click,
 *  copy or land on directly. `Segmented` lives in `components/ui`, which is
 *  deliberately free of the router.
 *
 *  **36px tall below `md` since MOB-1, not 44** — `TOUCH_HIT` rather than
 *  `TOUCH_TARGET`. The strip measured 50px on a phone (44px pill inside the
 *  container's `p-0.5` and border) for a row of module names, and five bands
 *  like it were half of the operator’s screen. The pills now paint 36 and stay 44 to a
 *  thumb; the 4px extension lands in the container's own padding, so it reaches
 *  past no neighbour. The strip is 42px.
 *
 *  **It is not hidden behind a tap, unlike the filters.** This is NAVIGATION:
 *  it says where you are as much as it offers where to go, and a module nav you
 *  have to open to read is a module nav you stop reading. 8px was the right
 *  trade; 42px to zero was not.
 *
 *  **Horizontal scroll rather than wrapping**, which is what 14-C's fixed
 *  height was protecting: Staff has six tabs, and wrapping them makes the bar
 *  two rows tall on one page and one row on the next, so the content below
 *  jumps as you move between them. `flex-shrink-0` on each pill is what makes
 *  scrolling actually happen — without it they compress instead, which is how
 *  the same six tabs measured 31px wide on a phone. */
export default function ModuleNav({
  ariaLabel,
  links,
  className,
}: {
  ariaLabel: string;
  links: ModuleNavLink[];
  className?: string;
}) {
  return (
    <nav
      aria-label={ariaLabel}
      className={cx(
        "inline-flex items-center gap-0.5 rounded-full bg-card-raised border border-border p-0.5",
        // ⚠️ `max-md:p-1` IS LOAD-BEARING, not spacing. `overflow-x-auto` makes
        // this a SCROLL CONTAINER, and CSS computes the other axis to `auto`
        // with it — so the strip clips on both axes, and `TOUCH_HIT`'s 4px
        // extension was being cut off at the border. The pills measured 40px to
        // a thumb instead of 44, on every module nav in the app, and the pill
        // itself was correct. 4px of padding gives the extension somewhere to
        // live inside the padding box, where overflow does not reach it.
        // The strip is 46px as a result (4 + 36 + 4 + 2 border), down from 50.
        //
        // ⚠️ AND `max-md:rounded-xl` IS PART OF THE SAME FIX, which is not
        // obvious and was measured rather than reasoned. Overflow clips to the
        // padding box WITH THE BORDER RADIUS APPLIED, and at `rounded-full` the
        // radius is half the strip's height — 23px — so near either end the
        // clip curves 18px inward along the last half-pixel of the extension.
        // The result was one pill per route measuring 42px while its identical
        // neighbours measured 44: whichever tab happened to sit under the
        // curve. At 12px the curve reaches 8.5px in and the pills clear it.
        // On a 46px strip `rounded-full` and `rounded-xl` are nearly the same
        // shape anyway; above `md` the pill group keeps its full radius.
        "max-md:p-1 max-md:rounded-xl",
        "max-w-full overflow-x-auto self-start",
        className,
      )}
    >
      {links.map((l) => (
        <NavLink
          key={l.to}
          to={l.to}
          end={l.end ?? false}
          className={({ isActive }) =>
            cx(
              "h-7 px-3.5 text-sm rounded-full font-medium whitespace-nowrap transition-colors",
              "flex flex-shrink-0 items-center justify-center gap-1.5",
              "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
              TOUCH_HIT,
              isActive ? "bg-accent-fill text-accent-fg" : "text-gray-500 hover:text-gray-900",
            )
          }
        >
          {l.label}
          {(l.badge ?? 0) > 0 && (
            <span className="h-4 min-w-4 px-1 rounded-full bg-red-500 text-red-fg text-xs font-semibold flex items-center justify-center leading-none">
              {l.badge}
            </span>
          )}
        </NavLink>
      ))}
    </nav>
  );
}
