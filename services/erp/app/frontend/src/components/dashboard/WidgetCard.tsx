import { ReactNode } from "react";
import { Link } from "react-router-dom";
import Icon from "@/components/Icon";
import { cx } from "@/components/ui";

// Shared card shell for dashboard widgets (Session 10, rebuilt on the design
// primitives in 14-B).
//
// Two sizing rules make a board of mixed widgets look even:
//   * `minBody` reserves a floor so a widget with two rows still matches the
//     one beside it instead of leaving a half-empty tile in the row.
//   * `scroll` caps a list and scrolls it inside the card (D60), so one busy
//     widget cannot stretch the whole row.
// Widgets with a hover popover (Cashflow) must leave `scroll` off — a scroll
// container clips anything positioned outside it.
export default function WidgetCard({
  title,
  linkTo,
  linkLabel,
  actions,
  children,
  scroll = false,
  minBody = true,
}: {
  title: string;
  linkTo?: string;
  linkLabel?: string;
  /** Controls that belong to this widget, left of the module link. */
  actions?: ReactNode;
  children: ReactNode;
  scroll?: boolean;
  minBody?: boolean;
}) {
  return (
    <section
      className={cx(
        "flex h-full min-w-0 flex-col",
        // A frame on the desktop, where widgets stand side by side. On a phone
        // they follow each other, and the heading already says where one ends.
        "md:rounded-xl md:border md:border-border md:bg-card",
      )}
    >
      {/* The heading is the way in: the module's name with an arrow, instead of
          a title in the middle and "Open mail", "Finance" or "Calendar" as a
          coloured link in the corner. the operator had it centred on 2026-07-26
          because the small grey capitals on the left were too easy to skim past;
          it is text of the size of a heading now, and stands above its list. */}
      <div className="flex min-h-11 items-center gap-2 md:px-4 md:pt-2">
        <h2 className="min-w-0 flex-1 truncate text-base font-semibold text-gray-900">
          {linkTo ? (
            <Link
              to={linkTo}
              title={linkLabel}
              className="inline-flex min-h-11 min-w-11 max-w-full items-center gap-0.5 rounded hover:text-accent-700 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
            >
              <span className="truncate">{title}</span>
              <Icon name="next" className="h-4 w-4 flex-shrink-0 text-gray-500" />
            </Link>
          ) : (
            title
          )}
        </h2>
        {actions && <div className="flex flex-shrink-0 items-center gap-2">{actions}</div>}
      </div>
      <div
        className={cx(
          // 4px on a phone too: a button in the heading and a tab right below it
          // each reach for 44px, and without them they meet and both lose some.
          "flex-1 min-w-0 pt-1 md:px-4 md:pb-4",
          minBody && "md:min-h-32",
          // No `overscroll-contain`: the wheel must fall through to the page
          // once this list is at its end, instead of stopping dead.
          scroll && "md:overflow-y-auto",
        )}
      >
        {children}
      </div>
    </section>
  );
}

/** "Loading…", "Inbox is empty.", "Nothing outstanding." — centred in the body
 *  the widget already reserves, so an empty tile reads as deliberate rather
 *  than as content that failed to arrive. */
export function WidgetNote({ children }: { children: ReactNode }) {
  return (
    <div className="flex h-full items-center md:justify-center md:text-center">
      <p className="py-1 text-sm text-gray-500">{children}</p>
    </div>
  );
}
