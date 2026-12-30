import { NavLink, useLocation } from "react-router-dom";
import { SELECTED, TAB_STRIP, TOUCH_HIT, cx } from "@/components/ui";
import { useActiveInView } from "@/lib/useActiveInView";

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
 *  **On a phone it is a line of words, not an object** (2026-12-30): no frame, no
 *  fill, edge to edge, the current section tinted. Framed and with a solid orange
 *  pill in it, the menu of a module weighed more than the module. It is not
 *  hidden behind a tap either, unlike the filters: this is NAVIGATION, it says
 *  where you are as much as where you can go.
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
  const { pathname } = useLocation();
  const strip = useActiveInView<HTMLElement>(
    [pathname, ...links.map((l) => `${l.label} ${l.badge ?? 0}`)].join("|"),
  );
  return (
    <nav
      ref={strip}
      aria-label={ariaLabel}
      className={cx(
        "inline-flex items-center gap-0.5 rounded-full bg-card-raised border border-border p-0.5",
        TAB_STRIP,
        "max-w-full overflow-x-auto no-scrollbar self-start",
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
              isActive ? SELECTED : "text-gray-500 hover:text-gray-900",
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
