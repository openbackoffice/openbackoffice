/* Core UI primitives (Session 14-A).
 *
 * One place that decides what a button, a field, a card and a table LOOK like,
 * so the next feature session composes instead of re-inventing. Before this the
 * primary button was hand-written in 52 files with slightly different padding
 * in each — that drift is exactly what a design refresh has to stop recurring.
 *
 * Shape follows the shadcn preset the operator picked (b27GcrRo, style "Rhea"):
 * pill buttons, generous card radius, 14px as the default UI size, tinted
 * surfaces instead of drop shadows.
 *
 * These are additive. Existing screens keep working on raw utilities; 14-B
 * migrates them screen by screen.
 */
import { createContext, forwardRef, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useIsMobile } from "@/lib/useIsMobile";
import { shouldDismissOnBackdrop } from "./modalDismiss";
import type {
  ButtonHTMLAttributes,
  InputHTMLAttributes,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
  ReactNode,
} from "react";
import { appLocale } from "@/lib/regional";

/** Tiny classname joiner — nothing here needs a dependency for this. */
export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

/** The touch floor, below `md` only (Session 23-B).
 *
 *  **This is the one place a px literal is right in a rem-based system.** §2's
 *  rule is that type, padding and radii scale together with `--ui-scale`, and
 *  that rule holds for everything a reader looks at. A fingertip is not one of
 *  those things: it is the same size at 150% as at 100%, so the floor it needs
 *  is absolute while everything around it grows.
 *
 *  Measured, which is why it is not simply `h-11`. At the shipped 125% default
 *  (D72) `h-9` already renders 45px and clears the line on its own; at 100% the
 *  same class is 36px and does not. A rem-based floor would therefore have been
 *  either too small at one scale or needlessly chunky at another, whereas
 *  `min-h` at the real number is exactly the floor and never more.
 *
 *  Above `md` it lifts entirely: a 35px toolbar control under a mouse is fine,
 *  and forcing 44px there would make every filter row on a laptop taller for
 *  nobody's benefit. */
export const TOUCH_TARGET = "min-h-[44px] min-w-[44px] md:min-h-0 md:min-w-0";

/** The same 44px floor, spent on the HIT AREA instead of on the picture
 *  (Session MOB-1, the operator’s decision at the scope sync, 2026-12-09).
 *
 *  **This is a restatement of rule 23-D, not a loosening of it.** The floor
 *  still says 44px and still applies to every control on a phone; what changed
 *  is which 44px. `TOUCH_TARGET` makes the PAINTED pill 44px tall, and a band
 *  of those plus its own padding is 52–56px. This one paints 36 and extends the
 *  pressable region 4px past the top and bottom edges, so a thumb still lands
 *  on 44 while the band costs 44 instead of 56. Shrink the hit area and the
 *  rule is broken; shrink only the paint and it is not.
 *
 *  **The arithmetic is the whole design, so it is written down.** 36 + 4 + 4 =
 *  44, exactly. That is why the visible floor is `min-h-[36px]` and not a
 *  suggestion: at `h-7` (28px) the same extension reaches 36 and fails, and the
 *  failure is invisible — the pill looks fine and the audit is the only thing
 *  that notices.
 *
 *  ⚠️ **It extends VERTICALLY ONLY, and that is a correctness constraint
 *  rather than a preference.** A horizontal extension in a `gap-1` row reaches
 *  4px into the neighbour, and then two things break at once: the neighbour
 *  collects an occlusion finding, and — worse, because nothing reports it — the
 *  extension steals the neighbour's taps. Width stays honest at `min-w-[44px]`
 *  for the icon buttons that need it; width is the cheap axis on a phone, and
 *  height is the one the operator is complaining about.
 *
 *  ⚠️ **AND THE BAND HAS TO HAVE 4px TO SPARE ABOVE AND BELOW. Where it does
 *  not, this utility is the wrong one.** The extension is free only because it
 *  reuses padding the band already had for looks: `StickyToolbar`'s `py-2`,
 *  the page header's `py-1.5`, the module nav's `p-1`. In a band with no
 *  padding it reaches into the CONTENT, and the mail list proved it within one
 *  sweep — the filter pill sits directly on the first message there, and its
 *  extension both covered that row (an occlusion finding) and still measured
 *  only 42px. Both symptoms, one cause.
 *
 *  So there is no free lunch in the arithmetic, and it is worth stating
 *  plainly: a 44px hit area always costs 44px of band. What MOB-1 buys is that
 *  the 44 is made of 36 of PAINT plus padding that was already being spent,
 *  instead of 44 of paint plus padding on top. Where a caller has no padding to
 *  reuse it must reserve the 8px itself with `max-md:my-1` — same height as
 *  `TOUCH_TARGET` would have been, but a 36px pill instead of a 44px one, which
 *  is the visual weight the operator was objecting to.
 *
 *  ⚠️ **NOT for `<input>` or `<select>`.** Neither renders `::before` — they
 *  are replaced elements — so the extension silently does not exist and the
 *  control is a 36px target. Fields keep `TOUCH_TARGET`, which is also the
 *  right answer for where they now live: below `md` the filters are inside a
 *  `FilterSheet`, and inside a sheet a 44px painted field is wanted.
 *
 *  Above `md` the extension is removed outright (`before:content-none`) rather
 *  than left in place invisibly. A 44px-tall cover over a 28px desktop pill
 *  would overlap its neighbours in the row above and below and take their
 *  clicks — the mouse bug version of the thing the warning above prevents. */
export const TOUCH_HIT =
  "relative min-h-[36px] min-w-[44px] md:min-h-0 md:min-w-0 " +
  // A 44px box centred on the control, NOT `-inset-y-1`.
  //
  // ⚠️ `-inset-y-1` was the first spelling and it is wrong on any control with
  // a border, which is most of them here. An absolutely positioned pseudo
  // resolves its insets against the nearest positioned ancestor's PADDING box,
  // so a 1px border takes 2px out of the box the extension grows from: the
  // filter pill measured 34 + 4 + 4 = 42 and failed the floor by two pixels,
  // on markup that looked exactly right. `top-1/2` plus a half-height
  // translate puts a box of a KNOWN height on the control's centre, and
  // borders cannot move a centre.
  //
  // `h-[44px]` rather than `h-11` for the same reason `TOUCH_TARGET` spells out
  // its numbers: a fingertip is the same size at 150% text scale as at 100%, so
  // the floor must not be a rem.
  "before:content-[''] before:absolute before:inset-x-0 " +
  "before:top-1/2 before:-translate-y-1/2 before:h-[44px] " +
  "md:before:content-none";

/** A square icon-only control in the app's chrome: the burger, the bell, the
 *  `?`, the camera, the avatar, a header's `⋯` (Session MOB-1).
 *
 *  It exists because the same eleven utilities were hand-written four times in
 *  `HeaderUtilities` and once more in `NotificationBell`, with the identical
 *  40-character class string copied each time — the drift this file was created
 *  to stop, one component later. MOB-1 had to change the height of all five,
 *  which is how the copies were found.
 *
 *  **36px below `md`, 44 above it.** The desktop keeps exactly the geometry it
 *  had; below `md` the painted square is 36 and `TOUCH_HIT` carries the
 *  pressable region back to 44. The 8px comes off the height of EVERY page
 *  header in the app, because this cluster is the tallest thing in the title
 *  row.
 *
 *  **The width stays 44 even below `md`**, from `TOUCH_HIT`'s `min-w`. It is
 *  tempting to take the 8px on both axes — the cluster is 188px of a 390px
 *  screen and the page title only gets 114 — but a horizontal extension would
 *  have to reach 4px into a `gap-1` row and would overlap the neighbour's,
 *  stealing its taps. Narrowing the cluster is a separate decision about what
 *  belongs in a phone's header, not a touch-target change. */
export const ICON_BUTTON =
  "flex items-center justify-center shrink-0 w-11 h-9 md:h-11 rounded-lg " +
  "text-gray-500 hover:bg-gray-100 hover:text-gray-800 transition-colors " +
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 " +
  TOUCH_HIT;

/* ------------------------------------------------------------------ Button */

type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "danger-ghost";
type ButtonSize = "sm" | "md";

// The touch floor is in the BASE rather than in each size, because `md` fails it
// too — at 100% text scale `h-9` is 36px, and only the 125% default happens to
// carry it over the line at 45px. A floor that depends on a user preference is
// not a floor.
//
// `whitespace-nowrap` is base too: every size is a FIXED-height pill, so a
// label that wraps does not become two readable lines, it becomes clipped
// text riding out of a 28px capsule ("⟳ Sync" broke after the glyph on
// the operator’s laptop, Mail toolbar, 2026-08-09). A squeezed button must hold its
// width and let the ROW deal with the shortage — wrap the row or drop a
// control, both of which are layout decisions the call site can see.
const BUTTON_BASE =
  "inline-flex items-center justify-center gap-1.5 rounded-full font-medium " +
  "whitespace-nowrap transition-colors disabled:opacity-40 disabled:pointer-events-none " +
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 " +
  TOUCH_TARGET;

// `accent-fg` is near-black on purpose — the bright company accents carry dark
// text at 7.0:1 (blue) and 9.9:1 (orange), where white would fail outright.
const BUTTON_VARIANTS: Record<ButtonVariant, string> = {
  primary: "bg-accent-fill text-accent-fg hover:bg-accent-fill-hover focus-visible:outline-accent-500",
  secondary:
    "bg-card-raised text-gray-800 border border-border-strong hover:bg-gray-100 hover:text-gray-900 focus-visible:outline-accent-500",
  ghost: "text-gray-500 hover:bg-gray-100 hover:text-gray-900 focus-visible:outline-accent-500",
  danger: "bg-red-600 text-red-fg hover:bg-red-700 focus-visible:outline-red-600",
  // A destructive action that must be findable but must not be the loudest
  // thing on the screen — "Delete permanently…" next to a plain "Deactivate".
  // It is a variant rather than `ghost` plus a red text class because two
  // `text-*` utilities on one element are decided by Tailwind's output order,
  // not by the class attribute, and the caller silently loses that race.
  "danger-ghost": "text-red-700 hover:bg-red-100 hover:text-red-800 focus-visible:outline-red-600",
};

const BUTTON_SIZES: Record<ButtonSize, string> = {
  sm: "h-7 px-3 text-xs",
  md: "h-9 px-4 text-sm",
};

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
}

/** The button's classes for an element that must stay a link — `<a>` to
 *  another site, `<Link>` to another screen (GUEST-COMM-2: "Open guest chat"
 *  and "Open CRM contact card" side by side). A link wearing hand-copied
 *  button classes is how the 52 drifting primaries started; this keeps one
 *  source for both. */
export function buttonClass(variant: ButtonVariant = "secondary", size: ButtonSize = "md"): string {
  return cx(BUTTON_BASE, BUTTON_VARIANTS[variant], BUTTON_SIZES[size]);
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "md", className, type = "button", ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={cx(BUTTON_BASE, BUTTON_VARIANTS[variant], BUTTON_SIZES[size], className)}
      {...rest}
    />
  );
});

/* ------------------------------------------------------------- Form fields */

const FIELD_BASE =
  "rounded-lg bg-card-raised border border-border-strong text-gray-900 " +
  "placeholder:text-fg-subtle transition-colors " +
  "focus:outline-none focus:border-accent-500 focus:ring-1 focus:ring-accent-500 " +
  "disabled:opacity-50 disabled:cursor-not-allowed " +
  // Same reasoning as the button: the floor belongs to every size, because a
  // `dense` select is 35px and even the default is 36px at 100% text scale.
  // `min-height` beats `height`, so the size variants below still own the
  // desktop geometry unchanged.
  TOUCH_TARGET;

// Size, padding and width live here rather than in FIELD_BASE because Tailwind
// emits `.h-7` before `.h-9`, `.text-xs` before `.text-sm` and `.w-auto` before
// `.w-full`: a caller passing the smaller class alongside the base would simply
// lose, whatever order the class attribute has. So the variant decides all
// three at once. Dense = a toolbar or settings control that sizes to its
// content; default = a form field that fills its column.
const FIELD_SIZE = {
  md: "w-full h-9 px-3 text-sm",
  dense: "w-auto h-7 px-2 text-xs",
  // `fluid`: same height and padding, but NO width — the parent's flex or grid
  // decides. This exists because the rule above cuts both ways. A row of
  // unequal fields (description grows, quantity is 5rem, price is 8rem) cannot
  // be built by passing `w-20` next to the base, since Tailwind emits `w-full`
  // last and the caller silently loses. That is not a case for fighting the
  // primitive with classes; it is a case the primitive has to name. Height and
  // padding stay owned here, so a fluid field still matches its neighbours.
  mdFluid: "h-9 px-3 text-sm",
  denseFluid: "h-7 px-2 text-xs",
} as const;

function fieldSize(dense?: boolean, fluid?: boolean) {
  if (fluid) return FIELD_SIZE[dense ? "denseFluid" : "mdFluid"];
  return FIELD_SIZE[dense ? "dense" : "md"];
}

type FieldSizing = { dense?: boolean; fluid?: boolean };

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement> & FieldSizing>(
  function Input({ className, dense, fluid, ...rest }, ref) {
    return <input ref={ref} className={cx(FIELD_BASE, fieldSize(dense, fluid), className)} {...rest} />;
  },
);

export const Select = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement> & FieldSizing>(
  function Select({ className, dense, fluid, ...rest }, ref) {
    return <select ref={ref} className={cx(FIELD_BASE, fieldSize(dense, fluid), className)} {...rest} />;
  },
);

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(
  function Textarea({ className, ...rest }, ref) {
    return (
      <textarea
        ref={ref}
        className={cx(FIELD_BASE, "w-full px-3 py-2 text-sm min-h-20", className)}
        {...rest}
      />
    );
  },
);

/** Label + field + hint/error, so spacing between them is decided once. */
export function Field({
  label,
  hint,
  error,
  htmlFor,
  children,
  className,
}: {
  label: string;
  hint?: string;
  error?: string | null;
  htmlFor?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={cx("space-y-1.5", className)}>
      <label htmlFor={htmlFor} className="block text-xs font-medium text-gray-500">
        {label}
      </label>
      {children}
      {error ? (
        <p className="text-xs text-red-600">{error}</p>
      ) : hint ? (
        <p className="text-xs text-gray-400">{hint}</p>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------- Card */

/** The standard panel. Elevation is a hairline ring plus a lighter surface —
 *  drop shadows are invisible on near-black, so they are not used. */
export function Card({
  children,
  className,
  as: Tag = "div",
}: {
  children: ReactNode;
  className?: string;
  // `nav` added in 23-A for the help page's topic list: a list of links to
  // other topics is navigation, and giving it the right element is what puts it
  // in a screen reader's landmark menu.
  as?: "div" | "section" | "article" | "nav";
}) {
  return <Tag className={cx("bg-card rounded-xl border border-border", className)}>{children}</Tag>;
}

export function CardHeader({
  title,
  subtitle,
  actions,
  className,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  /** Right-aligned controls. Kept in the header rather than floating in the
   *  body so the primary action of a panel is always in the same place. */
  actions?: ReactNode;
  className?: string;
}) {
  return (
    // `flex-wrap` plus a basis on the title block. The actions are
    // `flex-shrink-0` and the title block `min-w-0`, which on a phone means the
    // actions win everything: on /pos/products the header's controls needed
    // 664px in a 333px card and squeezed "Price list" to ZERO width — a
    // truncated heading showing nothing at all, while no overflow was reported
    // anywhere. `basis-full` makes the title claim its own row instead of
    // yielding, and the actions drop underneath.
    <div className={cx("flex items-start justify-between gap-3 flex-wrap px-4 py-3 border-b border-border", className)}>
      <div className="min-w-0 max-md:basis-full">
        <h2 className="text-base font-medium text-gray-900 truncate">{title}</h2>
        {subtitle && <p className="text-xs text-gray-400 mt-0.5">{subtitle}</p>}
      </div>
      {/* `flex-shrink-0` only from md up. With it on, the container refuses to
          go below its max-content width, so `flex-wrap` inside never fires and
          the row stayed 649px wide in a 333px card. Shrink-0 and wrap are not
          additive here — the first one cancels the second. */}
      {actions && (
        <div className="flex items-center gap-2 flex-wrap max-md:w-full md:flex-shrink-0">{actions}</div>
      )}
    </div>
  );
}

export function CardBody({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cx("p-4", className)}>{children}</div>;
}

/* ------------------------------------------------------------------ Badge */

type BadgeTone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";

const BADGE_TONES: Record<BadgeTone, string> = {
  neutral: "bg-gray-100 text-gray-600 border-gray-200",
  accent: "bg-accent-50 text-accent-700 border-accent-200",
  success: "bg-emerald-50 text-emerald-700 border-emerald-200",
  warning: "bg-amber-50 text-amber-700 border-amber-200",
  danger: "bg-red-50 text-red-700 border-red-200",
  info: "bg-sky-50 text-sky-700 border-sky-200",
};

export function Badge({
  tone = "neutral",
  children,
  className,
  title,
}: {
  tone?: BadgeTone;
  children: ReactNode;
  className?: string;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cx(
        "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-xs font-medium",
        BADGE_TONES[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

/* ------------------------------------------------------------------ Table */

/** Wrapper that owns horizontal overflow, so a wide table scrolls inside its
 *  card instead of pushing the whole page sideways. */
export function TableWrap({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cx("overflow-x-auto -mx-px", className)}>
      <table className="w-full text-sm">{children}</table>
    </div>
  );
}

export function Th({ children, className }: { children?: ReactNode; className?: string }) {
  return (
    <th
      className={cx(
        "text-left font-medium text-gray-500 text-xs px-3 py-2 bg-card-raised border-b border-border whitespace-nowrap",
        className,
      )}
    >
      {children}
    </th>
  );
}

export function Td({
  children,
  className,
  title,
  colSpan,
}: {
  children?: ReactNode;
  className?: string;
  /** Full text for a cell that truncates — a money amount or a long name must
   *  never be readable only in part. */
  title?: string;
  colSpan?: number;
}) {
  return (
    <td title={title} colSpan={colSpan} className={cx("px-3 py-2 border-b border-border text-gray-700", className)}>
      {children}
    </td>
  );
}

/* ------------------------------------------------------------------ Modal */

/** Centred dialog on a scrim. Click-outside and Escape both close it; the
 *  body stops propagation so a click inside never dismisses.
 *
 *  `!m-0` is load-bearing, not tidiness (found in Session 16, measured on
 *  /staff/absences which nothing in that session touched). A modal is almost
 *  always rendered as a sibling inside a `space-y-*` container, and Tailwind
 *  implements that as `margin-top` on every child after the first. A margin on
 *  a `position: fixed; inset: 0` element MOVES it: the scrim came out 20px too
 *  low with its bottom edge cut off by the same amount, at every viewport, on
 *  every screen with a dialog. It scales with the text size too — 1rem is 20px
 *  at the 125% default (D72) and 24px at 150%, so the biggest text setting had
 *  the worst offset.
 *
 *  It has to be `!`: `space-y-4` compiles to
 *  `.space-y-4 > :not([hidden]) ~ :not([hidden])`, which outranks a plain
 *  `.m-0` on specificity, so the caller loses that race silently — the same
 *  class of trap the field-size props exist for.
 *
 *  A portal to `document.body` would also fix the geometry, and was rejected:
 *  since 14-C the accent colour resolves from the nearest `data-tenant`
 *  ancestor (Finance colours its own module), so moving dialogs out of the tree
 *  would quietly repaint Finance's dialogs in the global company's colour. */
export function Modal({
  title,
  onClose,
  children,
  footer,
  wide,
  dismissOnBackdrop = true,
}: {
  title: ReactNode;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
  /** Whether clicking the dark area closes the dialog. Default true, which is
   *  right for a dialog you can reopen unchanged. Pass false where closing
   *  would DISCARD something the person typed — see CampaignSection. */
  dismissOnBackdrop?: boolean;
}) {
  /** Where the mouse went DOWN. Load-bearing, and the fix for a bug that has
   *  been in every dialog in this app since 14-A (the operator, 2026-08-17: "ich
   *  ziehe den Cursor über alles, es schliesst das Fenster").
   *
   *  A `click` event fires on the nearest common ancestor of the mousedown and
   *  mouseup targets. Select text by dragging from inside the dialog and
   *  releasing past its edge, and that ancestor is the BACKDROP — so the
   *  backdrop's handler ran although nobody clicked the backdrop. The inner
   *  `stopPropagation` could not help: the event never travelled through the
   *  dialog at all.
   *
   *  Selecting text is not an exotic gesture, and it is what somebody does
   *  right before pressing the link button in a rich-text field. The cost was
   *  losing whatever had been typed. */
  const pressedBackdrop = useRef(false);
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 !m-0"
      onMouseDown={(e) => {
        pressedBackdrop.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        // The rule lives in `modalDismiss.ts` so it has a test of its own —
        // this bug shipped in every dialog of the app for months.
        if (
          shouldDismissOnBackdrop({
            enabled: dismissOnBackdrop,
            pressedBackdrop: pressedBackdrop.current,
            releasedOnBackdrop: e.target === e.currentTarget,
          })
        ) {
          onClose();
        }
      }}
      role="presentation"
    >
      <div
        role="dialog"
        aria-modal="true"
        className={cx(
          "w-full bg-card rounded-xl shadow-overlay max-h-[85vh] flex flex-col",
          wide ? "max-w-2xl" : "max-w-md",
        )}
      >
        <div className="flex items-center justify-between gap-3 px-4 py-3 border-b border-border flex-shrink-0">
          {/* min-w-0 so a long title (a knowledge-base path, a file name) can
              truncate instead of pushing the close button off the dialog. */}
          <h2 className="text-base font-medium text-gray-900 min-w-0">{title}</h2>
          <button
            onClick={onClose}
            aria-label="Close"
            className="text-gray-400 hover:text-gray-900 rounded-lg px-1.5 py-0.5 hover:bg-gray-100 transition-colors"
          >
            ✕
          </button>
        </div>
        <div className="p-4 overflow-y-auto">{children}</div>
        {footer && (
          <div className="flex items-center justify-end gap-2 px-4 py-3 border-t border-border flex-shrink-0">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------- Page furniture --- */

/** Section eyebrow — the preset's 12px + 0.05em tracking uppercase label. */
export function Eyebrow({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p className={cx("text-xs font-medium uppercase tracking-wider text-gray-500", className)}>
      {children}
    </p>
  );
}

/* ------------------------------------------------------- PageHeader slots -- */

/** What the app shell contributes to every page header (Session 23-B, D155).
 *
 *  `leading` is the burger that opens the mobile drawer, `utilities` the
 *  notification bell and the `?`. They are app-level — they need the router,
 *  react-query and the auth context — and this file is deliberately free of all
 *  three, so they arrive as nodes through a context that `Layout` fills rather
 *  than as imports. The primitives stay a leaf of the dependency graph.
 *
 *  `onMount` is how the shell learns that this route rendered a header at all.
 *  Since 23-B the bell lives HERE and nowhere else, so a route without a
 *  `PageHeader` is a route with no way to reach notifications — a silent
 *  failure worth a loud warning. */
const PageHeaderSlots = createContext<{
  leading?: ReactNode;
  utilities?: ReactNode;
  onMount?: () => () => void;
}>({});

export function PageHeaderSlotsProvider({
  leading,
  utilities,
  onMount,
  children,
}: {
  leading?: ReactNode;
  utilities?: ReactNode;
  onMount?: () => () => void;
  children: ReactNode;
}) {
  // Memoised on the nodes themselves: without this every Layout render hands
  // down a fresh object and re-renders the header of whatever screen is open.
  const value = useMemo(() => ({ leading, utilities, onMount }), [leading, utilities, onMount]);
  return <PageHeaderSlots.Provider value={value}>{children}</PageHeaderSlots.Provider>;
}

/** The top of a screen: what it is on the left, what you do here on the right.
 *
 *  Session 14-B rule — a screen has exactly ONE primary action and it always
 *  sits here, so the eye never has to hunt for it. Everything else on the
 *  screen is secondary or ghost. The title wraps rather than truncating: a
 *  clipped page title is worse than a two-line one.
 *
 *  **Session 23-B (D155) made this the app's only header bar.** Until then a
 *  separate `AppHeader` strip sat above the content with the bell and the `?`,
 *  and this bar sat directly beneath it — two bars in the same role, which read
 *  as a mistake the moment the operator opened the light theme (on dark, `--bg` and
 *  `--surface` are near enough that the seam disappears). The two are now one:
 *
 *      [burger] Title ................ [page actions] │ [bell] [?]
 *
 *  The divider is load-bearing, not decoration. Without it the bell reads as a
 *  third page action beside "Edit layout" — it belongs to the app, not to the
 *  screen, and the rule stays out of the page's own action group.
 *
 *  **It stays put while the page scrolls** (the operator’s choice at the scope sync).
 *  That costs the same anatomy `StickyToolbar` documents — a bleed that tracks
 *  `<main>`'s padding and an opaque strip above the bar — because content
 *  scrolls THROUGH padding while a sticky child pins below it. It also means a
 *  page-level list now has TWO pinned bars, so `StickyToolbar` reads this one's
 *  measured height out of `--page-header-h` instead of assuming `top-0`. */
export function PageHeader({
  title,
  subtitle,
  actions,
  reserveActions,
  meta,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  /** Keep the actions row at one control's height even on a page of this
   *  module that has no actions (Session MOB-1).
   *
   *  It replaces a wrapper the three module shells each added by hand —
   *  `<div className="min-h-9 flex items-center gap-2 flex-wrap justify-end">`
   *  in `RentalsNav`, `StaffNav` and `PosNav` — whose purpose was exactly this:
   *  Rentals has eight top-level pages and two of them pass no actions, so
   *  without a reservation the module nav jumps 44px as you move between them.
   *
   *  ⚠️ **That wrapper also broke Zug 3 silently, and it is the reason this
   *  prop exists rather than the wrapper.** It made three buttons into ONE DOM
   *  child of the actions row, so the overflow counted one action and never
   *  appeared, and `:not(:first-child)` had nothing to hide. `/rentals` stayed
   *  at 96px of page actions through two rounds of measurement that each said
   *  the fix had done nothing. A reservation belongs to the header; a wrapper
   *  that changes the shape of the tree does not. */
  reserveActions?: boolean;
  /** Page metadata for the top-right corner — the tenant badge, and so far
   *  nothing else (FB3).
   *
   *  It exists because the two places it could otherwise go are both wrong, and
   *  both were tried. In the TITLE it floats mid-sentence next to the contact's
   *  name, which is what the operator objected to first. In `actions` it queues with
   *  Edit and New invoice, so it reads as a button you failed to click — and on
   *  md+ that cluster sits inboard of the utilities, so it is not in the corner
   *  either.
   *
   *  Here it shares the utilities' cluster: genuinely the upper right, and
   *  visually grouped with the other things that describe the page rather than
   *  act on it. Rendered before the bell so the two app-wide icons keep the
   *  outermost position they have on every route. */
  meta?: ReactNode;
}) {
  const { leading, utilities, onMount } = useContext(PageHeaderSlots);
  const ref = useRef<HTMLDivElement | null>(null);

  /* How many page actions there are, and whether the extra ones are showing
   * (MOB-1). Counted off the DOM rather than off `actions`, for the reason
   * spelled out at the row itself: a fragment is one React child and several
   * DOM ones, and it is the DOM ones a thumb has to fit on the screen. */
  const actionsRef = useRef<HTMLDivElement | null>(null);
  const [actionCount, setActionCount] = useState(0);
  const [actionsOpen, setActionsOpen] = useState(false);

  useEffect(() => onMount?.(), [onMount]);

  // After paint, and again whenever the page swaps its actions out (Finance
  // switches a whole `Segmented` when the tab changes). A count that was taken
  // once would leave the trigger behind on a route that grew an action.
  useLayoutEffect(() => {
    const el = actionsRef.current;
    if (!el) {
      setActionCount(0);
      return;
    }
    const publish = () => setActionCount(el.children.length);
    publish();
    const observer = new MutationObserver(publish);
    observer.observe(el, { childList: true });
    return () => observer.disconnect();
  }, [actions]);

  // A route change leaves the previous screen's extra actions expanded, which
  // on the next page is a second header row nobody opened.
  useEffect(() => setActionsOpen(false), [actions]);

  // Publish the real height rather than a constant. It varies with the text
  // scale (D72: 100–150%), with a title that wraps to two lines, and with
  // actions that wrap on a phone — every one of those would silently misalign a
  // hard-coded offset, and this is precisely the class of number the session
  // brief says to measure instead of guess.
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const publish = () =>
      document.documentElement.style.setProperty("--page-header-h", `${el.offsetHeight}px`);
    publish();
    const observer = new ResizeObserver(publish);
    observer.observe(el);
    return () => {
      observer.disconnect();
      document.documentElement.style.removeProperty("--page-header-h");
    };
  }, []);

  return (
    <div
      ref={ref}
      // Declares itself CHROME rather than content, for the audit's chrome-share
      // check (23-C). Marked here rather than sniffed by class name in the
      // script: what counts as chrome is a fact about this component, and a
      // measurement that guesses from styling goes stale the first time the
      // styling changes.
      data-chrome="page-header"
      /* the operator, 2026-08-02, third pass — and the three notes he gave turned out
         to be ONE change, which is why they are handled together:

         · "beim scrollen soll der header verschwinden - er schneidet den content
           raus". It is no longer `sticky`. It scrolls away like any other
           content, and the cover strip that used to hide <main>'s padding
           behind it went with it — there is nothing left to hide.
         · "alle header inhalte müssen mit dem logo horizontal aligned sein".
           This is the SAME fact from the other side. The bar lived inside
           <main>, so it started 24px down while the sidebar's logo started at
           0, and its contents were centred 12px below the logo's centre. The
           negative top margin pulls it out of that padding; the matching
           padding puts the breathing room back INSIDE the bar. Now both bands
           are 0..81 and both centres land on the same line.
         · The two vertical rules are gone (see below).

         The horizontal bleed stays for the reason it always had: `border-b`
         has to run edge to edge through <main>'s side padding rather than stop
         short of it, which is what makes it read as one line with the sidebar's.

         `py-1.5`, halved from `py-3`: the bar was 69px for a 32px title. The
         controls keep their own 44px touch floor, so nothing below md got
         harder to hit — the bar just stopped reserving space around them.
         `md:items-center` puts the logo, the wordmark and the title on one
         line; `items-start` stays below md, where the bar wraps to two rows. */
      /* The bar belongs to the APP, so it is as wide as the content area and
         not as wide as the page that happens to render it (2026-08-07).
         `--main-w` is <main>'s own clientWidth, published by `Layout`; the
         negative margins already put this element's left edge on <main>'s left
         edge, so that number is exactly the span from there to the right one.
         Without it, the eleven screens that wrap themselves in a reading-width
         box (invoice form, new employee, booking, MyPage, and `PageState`'s own
         loading branch) dragged the divider and the bell inward with them —
         which is what made the header appear to jump between routes.
         `max-w-none` because those same wrappers would otherwise clamp it
         straight back. The var falls back to `auto` for the first paint before
         the observer runs, and for any render outside `Layout` (the login
         screen). */
      style={{ width: "var(--main-w, auto)" }}
      className="-mt-4 sm:-mt-6 -mx-4 px-4 sm:-mx-6 sm:px-6 py-1.5 bg-surface border-b border-border
                 max-w-none flex flex-wrap items-start md:items-center gap-x-2 md:gap-x-3 gap-y-2"
    >
      {leading}

      {/* Fixed position, NOT centred (the operator 2026-08-02, second look).
          It was briefly centred, and centring is what made it move: the title
          sat in the middle of the space between the two clusters, so it slid
          left or right depending on whether THAT screen happened to carry a
          company selector or a "New invoice" button. Switching between Contacts
          and Finance moved the page name, which is the one label that should
          never move.
          Left-aligned inside `flex-1`, its left edge depends only on the
          leading cluster — the burger and a wordmark that never changes — so it
          lands on the same x on every route at a given text scale. Constant by
          construction rather than by arithmetic. */}
      {/* THE PAGE NAME NEVER BREAKS; THE ACTIONS MOVE INSTEAD.
          (the operator 2026-08-02, TC 1 and then again an hour later: first the
          buttons sat ON TOP of the invoice number, then my fix split it across
          two lines — "nun ist der titel viel zu gross, dass es den
          invoice-namen auf zwei zeilen splittet".)

          The arithmetic settles it, and it is worth writing down because it is
          not a styling opinion. At his window (1113px) and the DEFAULT text
          scale of 125%, the row has 874px: leading 124 + utilities 165 +
          actions 395 + gaps 36 = 720, leaving 154px for a title that needs 174.
          **Even at zero indent it does not fit on one row.** So the only layout
          that can work puts the actions on a row of their own, and every
          attempt to solve this by shrinking the title was solving the wrong
          problem.

          `md:min-w-min` is what makes that happen: the title claims the width
          of its longest WORD, so flex-wrap has to push the actions down rather
          than squeeze it. Below `md` the ordinary `min-w-0` still applies,
          where the actions already own a row of their own.

          (`min(min-content,100%)` was the first attempt and is INVALID CSS —
          `min()` takes lengths and percentages, not sizing keywords, so the
          browser dropped the whole declaration and the measurement said the
          fix had done nothing. It had: nothing.)

          ⚠️ `overflow-wrap` therefore differs by width, and the two halves are
          not a compromise — they answer different situations. Above `md` there
          is somewhere to give (a whole row for the actions), so the title must
          NOT break, and `anywhere` is actively harmful there: it lets a word
          break at any character, min-content collapses to one character, and
          the rule above silently does nothing. Below `md` there is nowhere to
          give — the actions already own a row and the bell shares the title's —
          so a long token has to break, and `break-words` alone does not manage
          it inside a nested flex row. Measured at 320px on this very page: the
          invoice number ran 121px out of its box, a bug that predates today and
          that only the new spill check could see.

          The indent stays viewport-relative for its one job — the title lands
          on the same x on every route at a given window size, so switching
          between Contacts and Finance never moves the page name. A percentage
          of the REMAINING space would differ per route, which is the thing
          the operator objected to in 23-C.

          **Below `md` the title is 16px, not 24 (F9, the operator 2026-11-15:
          "Dashboar / d" on his phone, on production and on a fork).** Measured
          at 375px: burger 44 + four utility icons 188 + padding and gaps leave
          the title 91px. At 24px "Dashboard" needs 122 and "Knowledge" 126; at
          18px still 91 and 94, so 18 was not enough. At 16px the longest module
          name ("Knowledge", 87) fits, with the gap cut from 12px to 8px giving
          it 99. 16px semibold is about the size a phone's own navigation bar
          uses for a screen title. The phone scale is pinned to 1 (`--ui-scale`
          in index.css), so these numbers do not move with the text-size setting.
          `hyphens-auto` for what still cannot fit (a long contact name, a 360px
          phone): a hyphen at a syllable rather than a cut after any letter.
          `py-1.5` centres a one-line title on the 36px icons beside it — it was
          `py-2.5` for the 44px ones, and MOB-1 took the icons down to 36 of
          PAINT (`ICON_BUTTON`, `TOUCH_HIT`) while leaving them 44 to a thumb.
          Both numbers have to move together or the shorter one buys nothing:
          the row is as tall as its tallest child. */}
      <div className="min-w-0 md:min-w-min flex-1 order-1 max-md:py-1.5 md:pl-[min(10rem,8vw)]">
        <h1 className="text-base md:text-xl font-semibold text-gray-900 break-words [overflow-wrap:anywhere] max-md:hyphens-auto md:[overflow-wrap:break-word]">
          {title}
        </h1>
        {subtitle && <p className="text-sm text-gray-400 mt-0.5 break-words">{subtitle}</p>}
      </div>

      {/* The `order` swap is the whole mobile answer, and it was measured rather
          than guessed: the operator chose "right, with a fine separation" at the scope
          sync, and on /finance at 375px that arrangement put the bell at x=389
          and the `?` at x=444 — off a 375px screen — while the bar itself grew
          to 207px, a quarter of the phone.
          So his arrangement governs from md up (actions, rule, utilities), and
          below it the two utility icons ride the TITLE row while the page's own
          actions take a row of their own via `w-full`. One instance either way:
          rendering the cluster twice behind `md:hidden` would mount two bells,
          each with its own open/closed state. */}
      {/* No rule before the utilities any more (the operator 2026-08-02: "die
          merkwürdigen vertikalen trennlinien … müssen weg"). D155 argued it was
          load-bearing — that without it the bell reads as a third page action.
          That argument was made when the bar had no bottom border and nothing
          else to structure it; with the horizontal rule back and the bar half
          its old height, the vertical ticks read as debris rather than as
          grouping. Spacing does the same job quietly. */}
      {/* `md:ml-auto` matters only when the row wraps: on a page whose actions
          need a line of their own, the bell and the `?` would otherwise land at
          the far LEFT of that second line, which reads as two unrelated
          toolbars. Pushed right, the second row is "page actions … app
          utilities" — the same reading order as the first. */}
      <div className="flex items-center gap-2 order-2 md:order-3 md:ml-auto">
        {/* Desktop only, and measured rather than assumed: below `md` this
            cluster shares the TITLE row (see the note above), which at 320px
            already holds a wrapping title plus the bell and the `?`. A third
            item there is the overflow class 23-D spent a session removing.
            The company is not lost on a phone — `data-tenant` still tints the
            page — it just stops being spelled out. */}
        {meta && <span className="hidden md:inline-flex">{meta}</span>}
        {/* `gap-1` between the icons themselves, so adding the badge to this
            cluster does not push the bell and the `?` apart on every route. */}
        <div className="flex items-center gap-1">{utilities}</div>
      </div>

      {(actions || reserveActions) && (
        /* ONE ROW BELOW `md`, WITH THE OVERFLOW BEHIND A TAP (MOB-1, Zug 3).
         *
         * This was the single most expensive band in the app and nobody had
         * measured it. On `/rentals` at 390px the three page actions — Week
         * sheet, Month sheet, New property — need 342px plus 16px of gaps in a
         * 358px row, so they wrapped: 96px of header for three buttons.
         * `/finance` was 102px, because a 262px `Segmented` and a 114px link
         * cannot share 358px either. Measured, not guessed, and the brief's
         * own estimate of 56px for this row was less than half of it.
         *
         * Collapsed it is 36px. The FIRST action stays painted — the operator’s
         * choice, and the right one: a screen has exactly one primary action
         * (the 14-B rule) and burying it would make the common case slower to
         * reach, not faster. The rest are one tap away, which is the budget he
         * set ("filtern etc darf über einen klick mehr erreichbar bleiben").
         *
         * ⚠️ IT HIDES BY CSS AND COUNTS BY DOM, and both halves are deliberate.
         *
         * `actions` is an opaque `ReactNode`: every caller passes either one
         * element or a fragment of them, and there is no way to take the first
         * child out of that and re-render the others somewhere else.
         * `Children.toArray` does not help — a fragment counts as ONE child, so
         * the four pages that pass `<>…</>` would report a single action and
         * the overflow would never appear on the screens that need it most.
         * Hiding with a `:not(:first-child)` selector needs no knowledge of
         * the contents at all, and fragments flatten in the DOM, so the
         * selector sees the real buttons. The selector lives in `index.css`
         * because Tailwind silently refuses to emit it as a utility; the note
         * there is the one worth reading.
         *
         * Whether there IS an overflow is then a question about the DOM, and it
         * is answered by counting children after mount rather than by asking
         * React. One action and the `⋯` does not render at all; a page must
         * never grow a menu that opens to nothing.
         *
         * Above `md` every line of this is inert — `max-md:` on the hiding, the
         * trigger `md:hidden`, the row wrapping and right-aligning as before. */
        <div className="w-full md:w-auto order-3 md:order-2 flex items-center gap-2 min-h-9 md:flex-wrap md:justify-end">
          <div
            ref={actionsRef}
            // Collapsed: only the first action is painted, and the row cannot
            // wrap, so it is exactly one control tall. The hiding itself is a
            // rule in `index.css` keyed on this attribute — see the long note
            // there for why it is not a Tailwind utility.
            data-page-actions={actionsOpen ? "open" : "collapsed"}
            className={cx(
              "flex items-center gap-2 min-w-0 md:flex-wrap md:justify-end",
              actionsOpen && "max-md:flex-wrap",
            )}
          >
            {actions}
          </div>
          {actionCount > 1 && (
            <button
              type="button"
              onClick={() => setActionsOpen((v) => !v)}
              aria-expanded={actionsOpen}
              aria-label={actionsOpen ? "Fewer actions" : `${actionCount - 1} more actions`}
              className={cx(
                "md:hidden ml-auto rounded-full border border-border bg-card-raised px-3",
                "text-gray-700 hover:text-gray-900 inline-flex items-center justify-center",
                TOUCH_HIT,
              )}
            >
              <span aria-hidden>{actionsOpen ? "×" : "⋯"}</span>
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------- Segmented -- */

/** Mutually exclusive view/filter switch (Open|Completed|All, Month|Week|List).
 *  It was hand-written per screen with different padding each time; the active
 *  segment carries the company accent with the near-black label. */
export function Segmented<T extends string>({
  value,
  options,
  onChange,
  size = "md",
  ariaLabel,
  className,
}: {
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
  size?: "sm" | "md";
  ariaLabel?: string;
  className?: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={cx(
        "inline-flex items-center gap-0.5 rounded-full bg-card-raised border border-border p-0.5",
        // Scrolls sideways rather than pushing its container (23-B). The text
        // scale switcher is four options and wants 395px; the settings column
        // on a 375px screen is 273. Nothing here can be dropped — every option
        // is a value someone has to be able to pick — so the strip moves under
        // the finger instead. Same decision `ModuleNav` makes for the same
        // reason, and `flex-shrink-0` on the pills is what makes it scroll
        // rather than compress.
        "max-w-full overflow-x-auto",
        className,
      )}
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(opt.value)}
            className={cx(
              "rounded-full font-medium transition-colors whitespace-nowrap flex-shrink-0",
              "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
              size === "sm" ? "h-6 px-2.5 text-xs" : "h-7 px-3.5 text-sm",
              // These were the single biggest source of touch findings in the
              // 23-B sweep — 35px pills sitting 2.5px apart, so both halves of
              // WCAG 2.5.8 failed at once. Growing them is the cheaper fix than
              // spacing them: vertical room on a filter row is free on a phone,
              // and a wider gap would break the segmented control's whole point
              // of reading as one object.
              TOUCH_TARGET,
              active ? "bg-accent-fill text-accent-fg" : "text-gray-500 hover:text-gray-900",
            )}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

/* ------------------------------------------------------------ FilterChip -- */

/** A counting filter chip: a label, how many match, on or off.
 *
 *  Extracted in 23-B because it existed twice, character for character —
 *  ContactsPage and FinancePage each carried the same class string, the same
 *  active/inactive tones and the same `tabular-nums` count. The touch pass had
 *  to raise the height in both, which is the moment two copies stop being a
 *  tidiness question: the second one gets fixed a session later, or never.
 *
 *  `Segmented` is the neighbour to compare against and the reason this is not
 *  one: that control is a single choice out of a set and reads as one object,
 *  this is a set of independent toggles that wrap across lines. */
export function FilterChip({
  label,
  count,
  active,
  onToggle,
  title,
  ariaLabel,
}: {
  label: ReactNode;
  count?: number;
  active: boolean;
  onToggle: () => void;
  title?: string;
  /** Give this whenever the visible label alone would read wrong. Finance says
   *  "sent, 3 invoices" because "Sent 3" computes as a status named "Sent 3". */
  ariaLabel?: string;
}) {
  const name =
    ariaLabel ?? (typeof label === "string" && count !== undefined ? `${label}, ${count}` : undefined);
  return (
    <button
      type="button"
      aria-pressed={active}
      aria-label={name}
      title={title}
      onClick={onToggle}
      className={cx(
        "inline-flex items-center justify-center gap-1.5 h-7 px-2.5 rounded-full border text-xs font-medium",
        "transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
        TOUCH_TARGET,
        active
          ? "bg-accent-fill text-accent-fg border-accent-500"
          : "bg-card-raised text-gray-500 border-border hover:text-gray-900",
      )}
    >
      <span>{label}</span>
      {count !== undefined && (
        <span className={cx("tabular-nums font-normal", !active && "text-gray-400")}>{count}</span>
      )}
    </button>
  );
}

/* ------------------------------------------------------------------ Stat -- */

/** Label plus one figure. `size` is the container's decision, not the value's —
 *  a number never grows out of its tile, it starts smaller on narrow screens
 *  and steps up when there is room. */
export function Stat({
  label,
  value,
  hint,
  tone = "text-gray-900",
  size = "md",
  badge,
  title,
}: {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tone?: string;
  /** `xs` is for a money figure in a three-across strip: a currency-prefixed
   *  amount is far longer than the counts these steps were sized for, and at
   *  `sm` a five-digit ZAR total already truncated in a 290px tile. */
  size?: "xs" | "sm" | "md";
  badge?: ReactNode;
  /** Full text for a figure that truncates — a money amount must never be
   *  readable only in part, so the ellipsis always has the whole value behind
   *  it on hover. */
  title?: string;
}) {
  return (
    <div className="min-w-0">
      <div className="flex items-center gap-1.5 min-w-0">
        <Eyebrow className="truncate">{label}</Eyebrow>
        {badge}
      </div>
      <p
        title={title}
        className={cx(
          "font-semibold mt-1 tabular-nums truncate",
          size === "xs" ? "text-lg sm:text-xl" : size === "sm" ? "text-xl sm:text-2xl" : "text-2xl sm:text-3xl",
          tone,
        )}
      >
        {value ?? "–"}
      </p>
      {hint && <p className="text-xs text-gray-400 mt-0.5 truncate">{hint}</p>}
    </div>
  );
}

/* ------------------------------------------------------------ ScrollArea -- */

const SCROLL_MAX = {
  sm: "max-h-32",
  md: "max-h-64",
  lg: "max-h-96",
  xl: "max-h-128",
} as const;

/** A list that scrolls inside its card instead of stretching the page (D60).
 *
 *  Scroll chaining is deliberately left at the browser default. The first cut
 *  used `overscroll-contain`, and the operator hit exactly what that does: the wheel
 *  stops dead once the inner list reaches its end, so you have to hunt for a
 *  patch of page that still scrolls. Default behaviour is the rule he asked
 *  for: the element under the cursor scrolls first, and when it has nothing
 *  left, the page takes over. */
export function ScrollArea({
  children,
  max = "md",
  className,
}: {
  children: ReactNode;
  max?: keyof typeof SCROLL_MAX;
  className?: string;
}) {
  return <div className={cx("overflow-y-auto", SCROLL_MAX[max], className)}>{children}</div>;
}

/* ------------------------------------------------------------- FilePicker */

/** Our own trigger over a hidden native file input.
 *
 *  The native control labels itself in the OS language — on the operator’s machine
 *  "Datei auswählen" / "Keine ausgewählt", which is not a string of ours and
 *  cannot be translated. The only fix is to hide the native field and put our
 *  own button in front (14-C, carried from the round-(a) feedback). Single
 *  file; the parent owns `file` so a successful upload can clear it. */
export function FilePicker({
  file,
  onChange,
  accept,
  disabled,
  buttonLabel = "Choose file…",
  // ⚠️ **Was hier steht, wenn nichts gewählt ist, wird als Urteil über die
  // ganze Umgebung gelesen.** Der Standard „No file selected" ist richtig, wo
  // der Wähler allein steht (Mitarbeiterfoto, POS-Import). Er ist FALSCH, wo
  // daneben eine Mediathek sitzt: im Composer hat the operator am 2026-09-10 daraus
  // geschlossen, sein Video sei nicht angekommen, obwohl der Satz nur „du
  // hast keine NEUE Datei zum Hochladen gewählt" heisst — die angehängten
  // Medien stehen in einem eigenen Raster darunter.
  emptyLabel = "No file selected",
  capture,
  className,
}: {
  file: File | null;
  onChange: (file: File | null) => void;
  accept?: string;
  disabled?: boolean;
  buttonLabel?: string;
  emptyLabel?: string;
  /** Hand the choice straight to the phone's camera (EXP-1). `environment` is
   *  the rear lens, which is the one pointed at a till slip.
   *
   *  This is the plain file input doing it, not getUserMedia: the OS camera app
   *  takes the picture and hands back a file, so there is no camera permission
   *  to grant, no secure context needed and nothing to render a preview of.
   *  That matters here because the ERP is reached over https with the box's own
   *  certificate — `getUserMedia` would be refused on exactly that screen.
   *
   *  Desktop browsers ignore the attribute and show the normal file dialog, so
   *  the same control serves both without a branch. */
  capture?: "environment" | "user";
  className?: string;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  // When the parent clears the file (after an upload), the native input must
  // forget it too — otherwise picking the same file again fires no change
  // event and the picker looks dead.
  useEffect(() => {
    if (file === null && inputRef.current) inputRef.current.value = "";
  }, [file]);
  return (
    // `flex-wrap` so the label drops under the button rather than pushing the
    // pair wide: "Add photo…" plus "No file selected" wants 208px, and the
    // staff record's photo column has 133 on a phone. `truncate` alone could
    // not save it, because a truncating element still reports its full
    // min-content width to the flex line it sits on.
    <span className={cx("inline-flex flex-wrap items-center gap-2 min-w-0", className)}>
      <input
        ref={inputRef}
        type="file"
        accept={accept}
        capture={capture}
        className="hidden"
        tabIndex={-1}
        aria-hidden="true"
        onChange={(e) => onChange(e.target.files?.[0] ?? null)}
      />
      <Button size="sm" disabled={disabled} onClick={() => inputRef.current?.click()}>
        {buttonLabel}
      </Button>
      <span className={cx("text-xs truncate max-w-48", file ? "text-gray-700" : "text-gray-400")} title={file?.name}>
        {file ? file.name : emptyLabel}
      </span>
    </span>
  );
}

/* ---------------------------------------------------------- StickyToolbar */

/** Clearance the pinned toolbar's cover strip needs above itself, as PADDING
 *  on the section that contains the bar — never a margin on the bar itself.
 *  An adjacent margin collapses with the section's own (`max(16, 12)` stays
 *  16), which is exactly how the first cut in package (b) clipped 8px off the
 *  page header's buttons while looking correct in the diff.
 *
 *  `max-md:pt-1.5` since MOB-1: 12px of clearance above a bar whose own padding
 *  MOB-1 halved is 12px of a phone's fold spent on nothing. 6px still separates
 *  the bar from the nav above it; the clearance exists so the strip has
 *  somewhere to paint, not to space the page out. */
export const TOOLBAR_CLEARANCE = "pt-3 max-md:pt-1.5";

/** D60 for a page-level list: the filters and the primary action pin to the
 *  top while the page scrolls normally. A dashboard widget caps its own height
 *  instead — it must not stretch its row; here the list IS the page and an
 *  inner scroll box would waste the viewport it needs.
 *
 *  Anatomy, each part learned by measuring (package b):
 *  - `-mx-6 px-6` reaches back into <main>'s padding so the opaque strip spans
 *    the full width and content passes cleanly beneath it, not beside it.
 *  - The cover strip above the bar: <main> carries 24px of padding, content
 *    scrolls THROUGH padding rather than being clipped by it, while a sticky
 *    child pins BELOW it. Without the strip the top slice of a card scrolls
 *    visibly above the pinned bar.
 *  - The section around the bar must reserve TOOLBAR_CLEARANCE above it,
 *    because the strip paints whether or not the bar is stuck.
 *
 *  A popover that opens near this bar must outrank it deliberately: same
 *  z-index loses on document order (the bar usually comes later). Menu z-40,
 *  its click-catcher z-30. */
export function StickyToolbar({ children }: { children: ReactNode }) {
  return (
    // Session 23-A: the bleed and the strip TRACK <main>'s padding, which is
    // now `p-4 sm:p-6` so a phone does not spend 48px of a 375px screen on
    // margins. Leaving these at 6 would have reached 8px further than the
    // padding below sm — turning measurement trap 3 (a negative margin is not
    // overflow) into a real one, where the page genuinely scrolls sideways.
    //
    // `top-0` again since 2026-08-02. 23-B (D155) had this pin at
    // `--page-header-h` because the page header was sticky too and the two had
    // to stack; the header now scrolls away with the content (the operator: "beim
    // scrollen soll der header verschwinden - er schneidet den content raus"),
    // so there is nothing above this bar to make room for. Leaving the offset
    // would have parked the toolbar a header's height down the screen with
    // nothing filling the gap.
    <div
      data-chrome="toolbar"
      // `max-md:py-1` since MOB-1. At `py-3` a bar holding one 36px pill is
      // 60px tall, 24 of them padding — and on `/rentals` this bar, the module
      // nav and the page header were 293px of a 844px screen between them.
      //
      // 4px rather than 8 because the `FilterSheet` pill inside carries
      // `max-md:my-1` of its own: the 44px hit extension needs 4px of room on
      // each side and gets it from that margin, so a second 8px here was
      // padding around padding. It still reads as a band and not as a line,
      // because the bar has a border and a fill of its own.
      className="sticky top-0 z-20 relative -mx-4 px-4 sm:-mx-6 sm:px-6 py-3 max-md:py-1 bg-surface border-b border-border space-y-2"
    >
      {/* The cover strip that used to sit here is GONE (2026-08-02, the operator:
          "bei contacts verschwindet die trennlinie").
          It existed to hide <main>'s padding while this bar was pinned BELOW a
          sticky page header — content would otherwise have scrolled visibly
          through the gap between the two. Since the header stopped being sticky
          this bar pins at `top-0`, so the region the strip covered is off
          screen whenever the bar is stuck, and at rest the strip did nothing
          but paint over the header's own bottom border.
          Measured before removing: strip 45..69, header border at 56,
          `elementFromPoint` on the border line returned the strip. On Contacts
          it was visible because 23-C had also tightened that page's spacing, so
          the 24px strip finally reached far enough up to matter — the bug was
          latent everywhere, Contacts just closed the distance. */}
      {children}
    </div>
  );
}

/* ------------------------------------------------------------ FilterSheet -- */

/** Below `md`, the filters live in a sheet behind one button. Above it, nothing
 *  changes at all (D160, from the operator’s phone test of 23-B).
 *
 *  **The finding this answers is a sum, not an element.** Every filter chip on
 *  Finance passed contrast, size, touch and overflow on its own; there were
 *  simply SEVEN rows of them before the first invoice, so the first invoice was
 *  under the fold. The cause is two 23-B decisions that are each right alone —
 *  `TOUCH_TARGET` gives every chip a 44px floor, and what no longer fits wraps
 *  rather than overflows — which together turn one 35px row of eight chips into
 *  two 44px rows. The audit gained a chrome-share check in the same session so
 *  the question can at least be asked in future.
 *
 *  **A sheet from the bottom rather than an expanding row** (the operator’s choice):
 *  an expanding row still owns its space when collapsed and pushes content down
 *  again the moment it opens, which is the same problem one tap later.
 *
 *  ⚠️ **The desktop must not change. That is the acceptance condition of this
 *  component, not a nice-to-have.** Above `md` it returns its children and
 *  nothing else — no wrapper, no fragment with a class, nothing that can alter
 *  a flex row. The branch is on `useIsMobile()` rather than on CSS because the
 *  difference is one of ROLE: below `md` these controls are a modal dialog,
 *  above it they are part of the page. CSS cannot express that, and §5's drawer
 *  note says the same thing about the sidebar.
 *
 *  It carries `role="dialog"` + `aria-modal` so that measurement trap 8 applies
 *  and the occlusion check reads it as a deliberate cover rather than a fault. */
export function FilterSheet({
  activeCount = 0,
  title = "Filters",
  children,
}: {
  /** How many filters are narrowing the list right now. Shown on the button,
   *  because a closed sheet must not be able to hide the fact that a list is
   *  filtered — that is the one thing collapsing controls can genuinely break. */
  activeCount?: number;
  title?: string;
  children: ReactNode;
}) {
  const isMobile = useIsMobile();
  const [open, setOpen] = useState(false);

  // Above md: the page as it always was. Deliberately not `<>{children}</>`
  // wrapped in anything — see the warning above.
  if (!isMobile) return <>{children}</>;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        aria-expanded={open}
        className={cx(
          "inline-flex items-center gap-2 rounded-full border px-3 text-sm transition-colors",
          // `TOUCH_HIT` since MOB-1: this pill is the whole filter row on a
          // phone, so it sets the height of the band it sits in. 36 painted,
          // 44 to a thumb.
          //
          // `max-md:my-1` reserves the 8px the extension needs, because this
          // trigger cannot know what it is standing on. Inside a
          // `StickyToolbar` there is padding to spare; in the mail list the
          // pill sits DIRECTLY on the first message, and without the margin its
          // extension covered that row — the audit reported it as an occlusion
          // and as a 42px target in the same run.
          TOUCH_HIT,
          "max-md:my-1",
          activeCount > 0
            ? "border-accent-fill bg-accent-fill text-accent-fg"
            : "border-border bg-card-raised text-gray-700",
        )}
      >
        {title}
        {activeCount > 0 && (
          <span className="rounded-full bg-black/20 px-1.5 text-xs tabular-nums">{activeCount}</span>
        )}
      </button>

      {open && (
        <>
          <div
            className="fixed inset-0 z-40 bg-black/50"
            onClick={() => setOpen(false)}
            aria-hidden
          />
          <div
            role="dialog"
            aria-modal="true"
            aria-label={title}
            // Bottom sheet: it rises from the thumb rather than from the far
            // corner. `max-h-[80vh]` plus its own scroll so a long filter set
            // never pushes its own Done button off the screen.
            className="fixed inset-x-0 bottom-0 z-50 max-h-[80vh] overflow-y-auto rounded-t-2xl
                       border-t border-border bg-card p-4 pb-6 space-y-4 shadow-overlay"
          >
            <div className="flex items-center justify-between gap-3">
              <h2 className="text-base font-semibold text-gray-900">{title}</h2>
              <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
                Done
              </Button>
            </div>
            {children}
          </div>
        </>
      )}
    </>
  );
}

/* ----------------------------------------------------------- OverflowMenu -- */

/* The menu has to outrank a pinned toolbar, and by more than one step.
 *
 * A menu opens downward out of a page header, which is exactly where a sticky
 * toolbar sits — and the toolbar carries z-20 AND comes later in the document,
 * so an equal z-index loses on document order. The contact list's "New" menu was
 * z-20: both entries were fully painted over, the toolbar's cover strip taking
 * one and the chip row the other, leaving the menu's top edge as a thin line and
 * every click landing on the toolbar (the operator, 2026-07-26).
 *
 * The backdrop that closes the menu sits BETWEEN the two: above the page so a
 * click anywhere dismisses, below the menu so the entries stay clickable.
 *
 * These live here rather than in one page because 23-D needed the same knowledge
 * a second time, for the channel actions on Streams. */
export const MENU_Z = "z-40";
export const MENU_BACKDROP_Z = "z-30";

/** One menu entry's styling, for callers that have to own their own element —
 *  a `<Link>` cannot come from here without pulling the router into the
 *  primitives, and §5 keeps `components/ui` free of the router, react-query and
 *  the auth context.
 *
 *  The 44px floor is the same absolute one `TOUCH_TARGET` states, minus its
 *  `min-w`: a full-width row is already wide enough. It matters here because a
 *  closed menu is not in the DOM, so the touch check never saw these rows — at
 *  `py-1.5` they are 29px, and the contact list has had them since 14-C.
 *
 *  `flex` rather than `block` + a `max-md:` display override: two display
 *  utilities on one element are decided by Tailwind's output order, not by the
 *  class attribute (§5). One display, always. */
export const MENU_ITEM =
  "flex items-center w-full text-left px-3 py-1.5 text-sm text-gray-700 " +
  "hover:bg-gray-100 hover:text-gray-900 min-h-[44px] md:min-h-0";

/** A "⋯" trigger with a list of ACTIONS behind it.
 *
 *  Streams' channel header carried four buttons — Members, Mute, Settings,
 *  Archive — above the first message, which on a phone is most of the screen
 *  before any content. Same finding as the filter sheet, one screen over: each
 *  control was fine and the SUM was not.
 *
 *  Actions only, deliberately. A menu of destinations is navigation and wants
 *  real links; this one just calls functions, which is what lets it stay out of
 *  the router. */
export function OverflowMenu({
  label = "More actions",
  items,
  className,
}: {
  label?: string;
  items: { label: string; onSelect: () => void }[];
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) return null;
  return (
    <div className={cx("relative", className)}>
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={label}
        onClick={() => setOpen((v) => !v)}
        className={cx(
          "inline-flex items-center justify-center rounded-full border border-border",
          "bg-card-raised text-gray-700 hover:text-gray-900 px-3",
          // `TOUCH_HIT`: a trigger that lives in a chrome band (MOB-1).
          TOUCH_HIT,
        )}
      >
        <span aria-hidden>⋯</span>
      </button>
      {open && (
        <>
          <div className={cx("fixed inset-0", MENU_BACKDROP_Z)} onClick={() => setOpen(false)} />
          <div
            role="menu"
            aria-label={label}
            className={cx(
              "absolute right-0 mt-1 min-w-44 bg-card-raised border border-border rounded-lg",
              "shadow-overlay overflow-hidden py-1",
              MENU_Z,
            )}
          >
            {items.map((item) => (
              <button
                key={item.label}
                type="button"
                role="menuitem"
                className={MENU_ITEM}
                onClick={() => {
                  setOpen(false);
                  item.onSelect();
                }}
              >
                {item.label}
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

/* ---------------------------------------------------------- Waiting states -- */

/** One grey bar standing in for a line of content that has not arrived.
 *
 *  `animate-pulse` rather than a travelling shimmer: a shimmer needs a gradient
 *  that has to be re-derived per theme, and this has to read correctly in both
 *  (14-D). Opacity is deliberate here and is NOT the mistake trap 6 describes —
 *  there is no text inside to fail a contrast check. */
export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cx("bg-gray-200 rounded animate-pulse", className)} />;
}

/** A list waiting for its rows, in the shape the rows will take.
 *
 *  the operator’s choice at the 23-C scope sync: skeletons for LISTS, plain "Loading…"
 *  for detail pages and forms. The reasoning is where the jump is worst — a
 *  card grid resolving from empty to twelve tiles moves the whole page, while a
 *  detail page has one shape and settles into it.
 *
 *  `rows` should be the count that usually fits, not the count that could: a
 *  placeholder taller than the real list makes the page shrink on arrival,
 *  which is the same jump pointing the other way. */
export function SkeletonList({
  rows = 5,
  variant = "row",
  columns,
  cardClassName,
  className,
}: {
  rows?: number;
  /** `row` = a list line, `card` = a tile in a grid, `tile` = a stat tile. */
  variant?: "row" | "card" | "tile";
  /** REPLACES the default column classes — it does not sit beside them.
   *
   *  A prop rather than `className`, for the reason §5 gives about field size:
   *  two `grid-cols-*` utilities on one element are decided by Tailwind's
   *  output order, not by the class attribute, so a caller passing its own grid
   *  would lose the race silently on some screens and win on others. Staff and
   *  Rentals both need their real grid here — a placeholder in the wrong shape
   *  causes the jump it exists to prevent. */
  columns?: string;
  /** Height/padding of one placeholder tile, when the real card is taller than
   *  the default two lines (a rental card is 16rem). */
  cardClassName?: string;
  className?: string;
}) {
  if (variant === "card" || variant === "tile") {
    return (
      <div
        className={cx(
          "grid gap-3",
          columns ??
            (variant === "card"
              ? "grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4"
              : "grid-cols-2 sm:grid-cols-4"),
          className,
        )}
        role="status"
        aria-label="Loading"
      >
        {Array.from({ length: rows }).map((_, i) => (
          <div
            key={i}
            className={cx("rounded-xl border border-border bg-card p-3 space-y-2", cardClassName)}
          >
            <Skeleton className={cx("h-4", variant === "tile" ? "w-1/2" : "w-2/3")} />
            <Skeleton className="h-3 w-1/2" />
            {variant === "card" && <Skeleton className="h-3 w-1/3" />}
          </div>
        ))}
      </div>
    );
  }
  return (
    <div className={cx("space-y-2", className)} role="status" aria-label="Loading">
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="flex items-center gap-3 py-2">
          <Skeleton className="h-4 flex-1" />
          <Skeleton className="h-4 w-16 shrink-0" />
        </div>
      ))}
    </div>
  );
}

/** A whole page that cannot show its content yet — still loading, or failed.
 *
 *  **This exists so that a page cannot lose its header by accident** (23-C).
 *  Since D155 the notification bell and the `?` live in `PageHeader` and
 *  nowhere else, so any early `return` that skips it takes both off the screen.
 *  Seven detail pages did exactly that in fourteen places: the bell blinked out
 *  on every navigation and stayed gone for good on an error, which is precisely
 *  when someone wants the help link.
 *
 *  A dev-only guard in `Layout` shouts about it, but a guard reports a mistake
 *  that has already been made. This removes the shape of the mistake: there is
 *  one call, and the header is inside it.
 *
 *  `title` is what the page shows even before it knows WHICH one — "Invoice",
 *  "Contact", "Booking". Vague is fine; blank is not, because a header with no
 *  title reads as a rendering fault rather than as waiting. */
export function PageState({
  title,
  state,
  message,
  action,
  className = "max-w-4xl space-y-4",
}: {
  title: ReactNode;
  state: "loading" | "error";
  /** Only for `error` — the loading case says "Loading…" and nothing more. */
  message?: string;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div className={className}>
      <PageHeader title={title} />
      {state === "loading" ? (
        <p className="text-sm text-gray-400" role="status">
          Loading…
        </p>
      ) : (
        <EmptyState title={message ?? "This could not be loaded."} action={action} />
      )}
    </div>
  );
}

/** What a list shows when it has nothing to show. Centred, quiet, and with
 *  room for the action that would fix it.
 *
 *  **`compact` is for a list INSIDE a card** (23-D). The default `py-12` is
 *  right when the empty list is the whole screen and wrong when it is one panel
 *  of eight on a staff record — there, 96px of air per empty panel is most of
 *  the page. Same words, same structure, a third of the height.
 *
 *  The reason ~50 places wrote their own line instead of using this: an empty
 *  section on a detail page is a sentence, not a screen, and this component only
 *  offered the screen. */
/**
 * "You have an unsaved draft from 14:32" (FB1).
 *
 * Deliberately a strip above the form rather than a modal: a modal would demand
 * a decision before the person can even see which form they are looking at, and
 * the honest answer to "restore?" usually needs that context. Nothing is
 * restored until they say so.
 */
export function DraftRecoveryBar({
  savedAt,
  onRestore,
  onDiscard,
}: {
  savedAt: Date;
  onRestore: () => void;
  onDiscard: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2">
      <p className="text-sm text-amber-800 flex-1 min-w-0">
        Unsaved draft from{" "}
        {savedAt.toLocaleString(appLocale(), {
          hour: "2-digit",
          minute: "2-digit",
          day: "2-digit",
          month: "short",
        })}
        .
      </p>
      <div className="flex items-center gap-2 flex-shrink-0">
        <Button size="sm" variant="ghost" onClick={onDiscard}>
          Discard
        </Button>
        <Button size="sm" variant="primary" onClick={onRestore}>
          Restore
        </Button>
      </div>
    </div>
  );
}

export function EmptyState({
  title,
  hint,
  action,
  compact = false,
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
  compact?: boolean;
}) {
  return (
    <div className={cx("text-center", compact ? "py-6" : "py-12")}>
      <p className="text-sm text-gray-500">{title}</p>
      {hint && <p className="text-xs text-gray-400 mt-1">{hint}</p>}
      {action && <div className={cx("flex justify-center", compact ? "mt-3" : "mt-4")}>{action}</div>}
    </div>
  );
}
