import { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Card, Eyebrow, cx } from "@/components/ui";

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
    <Card className="flex flex-col min-w-0 h-full">
      {/* Three-column header: the title sits in the MIDDLE column and is
          centred over the card (the operator 2026-07-26, the small uppercase label
          left-aligned above left-aligned content was too easy to skim past).
          The outer columns are equal width so the centre stays the centre of
          the card and not the centre of the leftover space. */}
      <div className="flex items-center gap-3 px-4 pt-3.5 pb-2.5">
        <div className="flex-1 min-w-0" />
        <Eyebrow className="truncate text-sm text-gray-600 text-center">{title}</Eyebrow>
        <div className="flex-1 min-w-0 flex items-center justify-end gap-2">
          {actions}
          {linkTo && (
            <Link
              to={linkTo}
              className="text-xs font-medium text-accent-600 hover:text-accent-700 hover:underline whitespace-nowrap"
            >
              {linkLabel ?? "Open"}
            </Link>
          )}
        </div>
      </div>
      <div
        className={cx(
          "flex-1 min-w-0 px-4 pb-4",
          minBody && "min-h-32",
          // No `overscroll-contain`: the wheel must fall through to the page
          // once this list is at its end, instead of stopping dead.
          scroll && "overflow-y-auto",
        )}
      >
        {children}
      </div>
    </Card>
  );
}

/** "Loading…", "Inbox is empty.", "Nothing outstanding." — centred in the body
 *  the widget already reserves, so an empty tile reads as deliberate rather
 *  than as content that failed to arrive. */
export function WidgetNote({ children }: { children: ReactNode }) {
  return (
    <div className="h-full flex items-center justify-center text-center">
      <p className="text-sm text-gray-400">{children}</p>
    </div>
  );
}
