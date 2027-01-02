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
import { createPortal } from "react-dom";
import { createContext, forwardRef, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { formatDateTime } from "@/lib/datetime";
import Icon, { type IconName } from "@/components/Icon";
import { useActiveInView } from "@/lib/useActiveInView";
import { useIsMobile } from "@/lib/useIsMobile";
import { useVisualViewport } from "@/lib/useVisualViewport";
import { shouldDismissOnBackdrop } from "./modalDismiss";
import type {
  ButtonHTMLAttributes,
  CSSProperties,
  InputHTMLAttributes,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
  ReactNode,
} from "react";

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

/** Row actions that appear under the mouse, on a device that HAS one
 *  (MOB-MAIL, 2026-12-29). The row needs `group`.
 *
 *  A bare `opacity-0 group-hover:opacity-100` hides a control from a finger for
 *  good: nothing ever hovers, so nothing reveals it, yet it keeps its space and
 *  still takes the tap. Streams had an invisible "Delete permanently…" under
 *  every message on a phone, and six other rows had the same thing.
 *
 *  It asks for a mouse rather than for a width (`md:`) because a tablet is wide
 *  and has no hover either. */
export const REVEAL_ON_HOVER =
  "transition-opacity [@media(hover:hover)]:opacity-0 group-hover:opacity-100 " +
  "focus-within:opacity-100 focus-visible:opacity-100";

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
 *  36px painted everywhere. On a phone `TOUCH_HIT` carries the pressable region
 *  to 44 in height, and the width IS 44: a horizontal extension would reach into
 *  the neighbour's and steal its taps. */
export const ICON_BUTTON =
  "flex items-center justify-center shrink-0 w-11 h-9 md:w-9 rounded-lg " +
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
  // 36px painted, 44px to a thumb, since 2026-12-30. It painted the full 44 until
  // then, and a small secondary button on a phone was taller than the two lines
  // of text it belonged to.
  TOUCH_HIT;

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
  /** An icon in front of the label. The primary action of a screen wants one: on
   *  a phone it folds down to the icon while you scroll. */
  icon?: IconName;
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
  { variant = "secondary", size = "md", icon, className, type = "button", children, ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      // How a phone finds the one loud action of a screen; see `PhoneHeader`.
      data-primary={variant === "primary" || undefined}
      className={cx(BUTTON_BASE, BUTTON_VARIANTS[variant], BUTTON_SIZES[size], className)}
      {...rest}
    >
      {icon ? (
        <>
          <Icon name={icon} />
          <span data-label>{children}</span>
        </>
      ) : (
        children
      )}
    </button>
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
  "min-h-[44px] md:min-h-0 " +
  // Not `TOUCH_TARGET`, whose `min-w-[44px] md:min-w-0` Tailwind emits after a
  // caller's `min-w-40` (2026-12-31). A dozen rows asked for a floor under their
  // field, so that the button beside it would wrap, and none of them had one: a
  // field that said 160px was 79. The named steps are emitted in order of size, so
  // against this one a larger floor wins.
  "min-w-11";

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

/** For a panel that is the whole page: on a phone it has no frame of its own.
 *  The screen is already a rectangle, and border plus padding took 60 of 390
 *  pixels from every field in it. */
export const FLAT_ON_PHONE =
  "max-md:rounded-none max-md:border-0 max-md:bg-transparent max-md:p-0";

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
    // anywhere. `basis-40` is the room the title insists on: one small button
    // still fits beside it, a row of controls drops underneath.
    <div className={cx("flex items-start justify-between gap-3 flex-wrap px-4 py-3 border-b border-border", className)}>
      <div className="min-w-0 max-md:flex-1 max-md:basis-40">
        <h2 className="text-base font-medium text-gray-900 truncate">{title}</h2>
        {subtitle && <p className="text-xs text-gray-400 mt-0.5">{subtitle}</p>}
      </div>
      {/* `flex-shrink-0` only from md up. With it on, the container refuses to
          go below its max-content width, so `flex-wrap` inside never fires and
          the row stayed 649px wide in a 333px card. Shrink-0 and wrap are not
          additive here — the first one cancels the second. */}
      {actions && (
        <div className="flex items-center gap-2 flex-wrap md:flex-shrink-0">{actions}</div>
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
  // On a phone the dialog centres itself in what the keyboard leaves free
  // (MOB-MAIL). Centred in the whole screen, its lower half with the Save button
  // sat behind the keyboard as soon as a field had the focus.
  const isMobile = useIsMobile();
  const box = useVisualViewport(isMobile);
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 max-md:p-2 !m-0"
      style={box ? { top: box.top, height: box.height, bottom: "auto" } : undefined}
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
          "w-full bg-card rounded-xl shadow-overlay max-h-[85vh] max-md:max-h-full flex flex-col",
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
            className={cx(ICON_BUTTON, "-my-1 -mr-2.5 md:-mr-1.5")}
          >
            <Icon name="close" className="w-5 h-5" />
          </button>
        </div>
        <div className="p-4 overflow-y-auto">{children}</div>
        {footer && (
          <div className="flex flex-wrap items-center justify-end gap-2 px-4 py-3 border-t border-border flex-shrink-0">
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
 *  `utilities` is the search and the bell, `leading` the wordmark a desktop
 *  shows, `back` the way out of a record on a phone. They are app-level — they
 *  need the router, react-query and the auth context — and this file is
 *  deliberately free of all three, so they arrive as nodes through a context
 *  that `Layout` fills rather than as imports. The primitives stay a leaf of
 *  the dependency graph.
 *
 *  `onMount` is how the shell learns that this route rendered a header at all.
 *  Since 23-B the bell lives HERE and nowhere else, so a route without a
 *  `PageHeader` is a route with no way to reach notifications — a silent
 *  failure worth a loud warning.
 *
 *  `options` is a place in the phone's header that a page's own controls can
 *  move into. `FilterSheet` puts its icon there, which is why a filter costs a
 *  phone no row of its own any more. */
const PageHeaderSlots = createContext<{
  leading?: ReactNode;
  utilities?: ReactNode;
  back?: ReactNode;
  onMount?: () => () => void;
  options?: HTMLElement | null;
  setOptions?: (el: HTMLElement | null) => void;
}>({});

export function PageHeaderSlotsProvider({
  leading,
  utilities,
  back,
  onMount,
  children,
}: {
  leading?: ReactNode;
  utilities?: ReactNode;
  back?: ReactNode;
  onMount?: () => () => void;
  children: ReactNode;
}) {
  const [options, setOptions] = useState<HTMLElement | null>(null);
  // Memoised on the nodes themselves: without this every Layout render hands
  // down a fresh object and re-renders the header of whatever screen is open.
  const value = useMemo(
    () => ({ leading, utilities, back, onMount, options, setOptions }),
    [leading, utilities, back, onMount, options],
  );
  return <PageHeaderSlots.Provider value={value}>{children}</PageHeaderSlots.Provider>;
}

interface PageHeaderProps {
  title: ReactNode;
  subtitle?: ReactNode;
  /** What you can DO here. Exactly one of them is `variant="primary"`, and it is
   *  the only loud thing on the screen.
   *
   *  Pass the buttons themselves, in a fragment, never wrapped in a `<div>`: a
   *  wrapper makes three buttons one DOM child, and the phone can then neither
   *  find the primary one nor fold the others away (MOB-1 lost two measuring
   *  rounds to exactly that). */
  actions?: ReactNode;
  /** WHICH company this screen is about, where that is a choice. It sits beside
   *  the title because it belongs to it ("Finance, tenant B"), not among the
   *  things you can do. */
  scope?: ReactNode;
  /** Page metadata for the top-right corner — the tenant badge, and so far
   *  nothing else (FB3). In the title it floats mid-sentence next to a name, in
   *  `actions` it reads as a button you failed to click. */
  meta?: ReactNode;
}

/** The top of a screen: what it is on the left, what you do here on the right.
 *
 *  A phone and a desktop get two different headers, not one that wraps
 *  (2026-12-30). Until then it was one row of flex items with thirty `max-md:`
 *  classes on it, and on a phone it came out as three rows of buttons above the
 *  first line of content. the operator, over a screenshot of the mail list: "guck mal
 *  das verhältnis zwischen buttons und inhalt stimmt ja gar nicht." What the two
 *  have in common is the contract above; what they look like is their own. */
export function PageHeader(props: PageHeaderProps) {
  const { onMount } = useContext(PageHeaderSlots);
  const isMobile = useIsMobile();
  useEffect(() => onMount?.(), [onMount]);
  return isMobile ? <PhoneHeader {...props} /> : <DesktopHeader {...props} />;
}

/** The box around the title and the company on a phone.
 *
 *  What is pressed is the `<select>` that lies over the company, 44px high. Centred
 *  on it, it would reach out below the header once the company stands in the second
 *  line, and take the taps of the tabs there. So it reaches further up than down, and
 *  the box cuts off what sticks out: 46px beside the title, 44 under it. */
const TITLE_AND_SCOPE =
  "-ml-1 flex h-12 min-w-0 flex-wrap content-center items-center gap-x-2 overflow-hidden pl-1 " +
  "[&_select]:-top-3.5 [&_select]:h-[54px] [&_select]:translate-y-0";

/** ONE row of 48px, and then the content.
 *
 *  · The title, and beside it, quietly, which company.
 *  · On the right only what is needed on every screen: search and the bell.
 *    The burger, the camera and the account moved into the bar at the bottom
 *    (`PhoneNav`), where a thumb reaches them.
 *  · The primary action is not up here at all. It floats at the bottom right,
 *    placed by the `data-page-actions` rules in index.css, because that is where
 *    the thumb is and because one loud thing is easier to find than five.
 *  · Every other action waits behind the three dots.
 *
 *  Title and company stand side by side, and the company goes under the title where
 *  the two do not fit (the operator, 2027-01-02). Both used to give way, and a phone of
 *  320px said "Ma… Umo…". Two lines of 24px are the same 48.
 *
 *  A record shows the way back instead of the app's icons, and its name in full,
 *  however long it is. A name may take two lines; the name of a module never has
 *  to. */
function PhoneHeader({ title, subtitle, actions, scope, meta }: PageHeaderProps) {
  const { back, utilities, setOptions } = useContext(PageHeaderSlots);
  const row = useRef<HTMLDivElement | null>(null);
  const [folded, setFolded] = useState(0);
  const [open, setOpen] = useState(false);

  /* How many actions are waiting behind the dots. Counted off the DOM rather
   * than off `actions`: a fragment is one React child and several DOM ones.
   *
   * `data-action` on <html> says that one of them floats at the bottom right, so
   * that the end of the page and the toasts keep clear of it (index.css). */
  useLayoutEffect(() => {
    const el = row.current;
    const root = document.documentElement;
    if (!el) {
      setFolded(0);
      return;
    }
    const count = () => {
      const all = [...el.children];
      const quiet = all.filter((child) => !isPrimaryAction(child));
      setFolded(quiet.length);
      root.toggleAttribute("data-action", quiet.length < all.length);
    };
    count();
    const observer = new MutationObserver(count);
    observer.observe(el, { childList: true });
    return () => {
      observer.disconnect();
      root.removeAttribute("data-action");
    };
  }, [actions]);
  useEffect(() => setOpen(false), [title]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);

  const text = typeof title === "string" ? title : undefined;
  return (
    <div
      data-chrome="page-header"
      style={{ width: "var(--main-w, auto)" }}
      // `-mb-3` eats most of the `space-y-4` a page puts between its parts: the
      // row is 48px around an 18px title, so the air is already in there.
      className="relative max-w-none -mt-4 -mx-4 -mb-3 px-4"
    >
      <div className={cx("flex min-h-12", back ? "items-start" : "items-center gap-1")}>
        {back}
        <div className={back ? "contents" : TITLE_AND_SCOPE}>
          <h1
            title={text}
            className={cx(
              "min-w-0 text-lg font-semibold text-gray-900",
              back ? "flex-1 break-words py-2.5 [overflow-wrap:anywhere]" : "truncate leading-6",
            )}
          >
            {title}
          </h1>
          {!back && scope && <div className="flex h-6 min-w-0 items-center">{scope}</div>}
        </div>
        {back && meta && <span className="ml-2 mt-3.5 flex-shrink-0">{meta}</span>}
        {/* The margin is the air inside an icon. Without one it pulled the badge
            to the edge of the screen. */}
        <div className={cx("ml-auto flex flex-shrink-0 items-center", back ? "pt-1.5" : "", (!back || folded > 0) && "-mr-2.5")}>
          <span ref={setOptions} className="contents" />
          {folded > 0 && (
            <button
              type="button"
              onClick={() => setOpen((v) => !v)}
              aria-expanded={open}
              aria-haspopup="menu"
              aria-label={folded === 1 ? "1 more action" : `${folded} more actions`}
              className={ICON_BUTTON}
            >
              <Icon name="more" className="w-5 h-5" />
            </button>
          )}
          {!back && utilities}
        </div>
      </div>

      {subtitle && (
        <div className={cx("pb-2 text-xs text-gray-500", back ? "-mt-1.5 pl-8" : "-mt-1.5")}>{subtitle}</div>
      )}

      {open && (
        <div className={cx("fixed inset-0", MENU_BACKDROP_Z)} onClick={() => setOpen(false)} aria-hidden />
      )}
      {actions && (
        <div
          ref={row}
          data-page-actions={open ? "open" : "collapsed"}
          onClick={(e) => {
            const target = e.target as Element;
            // A dialog that one of the actions opens lives inside this row. A
            // click in there is not a choice from the menu.
            if (target.closest('[role="dialog"]')) return;
            if (target.closest("a, button") && !target.closest("[data-keep-open]")) setOpen(false);
          }}
        >
          {actions}
        </div>
      )}
    </div>
  );
}

/** The button itself, or a link or a menu that holds nothing but the button. */
function isPrimaryAction(child: Element): boolean {
  return (
    child.hasAttribute("data-primary") ||
    ((child.tagName === "A" || child.hasAttribute("data-action-menu")) &&
      child.querySelector(":scope > [data-primary]") !== null)
  );
}

/** A bar of ONE height on every screen (2026-12-30).
 *
 *  The sidebar's logo block takes the same height, so the rule under both reads
 *  as one line (the operator, 2026-08-02), and so the menu below it no longer moves.
 *  It used to: the block borrowed the header's MEASURED height, the header grew
 *  with a subtitle or a second row of buttons, and the first menu entry sat at
 *  86px on Mail, 141 on Finance and 191 on POS.
 *
 *  So everything that made the bar taller now sits below the rule: a subtitle
 *  always, the actions only when they do not fit beside the title. Whether they
 *  fit is measured. CSS alone can wrap them, but it would wrap the search and
 *  the bell first, which come later in the row.
 *
 *  The title keeps its place on every route (same day, "das ist das einzige
 *  label das nie springen darf"): its left edge depends only on the wordmark. */
function DesktopHeader({ title, subtitle, actions, scope, meta }: PageHeaderProps) {
  const { leading, utilities } = useContext(PageHeaderSlots);
  const bar = useRef<HTMLDivElement | null>(null);
  const name = useRef<HTMLSpanElement | null>(null);
  const row = useRef<HTMLDivElement | null>(null);
  const icons = useRef<HTMLDivElement | null>(null);
  const [below, setBelow] = useState(false);
  const hasActions = Boolean(actions || scope);

  useLayoutEffect(() => {
    const el = bar.current;
    if (!el || !row.current) return;
    const measure = () => {
      if (!bar.current || !name.current || !row.current || !icons.current) return;
      const style = getComputedStyle(bar.current);
      const room =
        bar.current.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
      const gap = parseFloat(style.columnGap) || 0;
      const buttons = [...row.current.children] as HTMLElement[];
      const between = parseFloat(getComputedStyle(row.current).columnGap) || 0;
      // `offsetLeft` is already relative to the bar, which is positioned. The
      // name is measured on its own span: the `h1` around it stretches, so its
      // width says how much room there is and not how much is needed.
      const needed =
        name.current.offsetLeft - parseFloat(style.paddingLeft) +
        name.current.scrollWidth +
        buttons.reduce((sum, b) => sum + b.offsetWidth, 0) + between * Math.max(0, buttons.length - 1) +
        icons.current.offsetWidth +
        gap * 2;
      setBelow(needed > room);
    };
    measure();
    const resize = new ResizeObserver(measure);
    resize.observe(el);
    resize.observe(name.current!);
    for (const child of row.current.children) resize.observe(child);
    const change = new MutationObserver(measure);
    change.observe(row.current, { childList: true, subtree: true, characterData: true });
    return () => {
      resize.disconnect();
      change.disconnect();
    };
  }, [actions, scope, title]);

  return (
    <div
      ref={bar}
      data-chrome="page-header"
      /* The bar belongs to the APP, so it is as wide as the content area and
         not as wide as the page that happens to render it (2026-08-07).
         `--main-w` is <main>'s own clientWidth, published by `Layout`; the
         negative margins already put this element's left edge on <main>'s left
         edge, so that number is exactly the span from there to the right one.
         `max-w-none` because a page's own reading width would otherwise clamp it
         straight back. */
      style={{ width: "var(--main-w, auto)" }}
      className="relative max-w-none -mt-6 -mx-6 px-6 flex flex-wrap items-center gap-x-3
                 before:absolute before:inset-x-0 before:top-14 before:border-t before:border-border"
    >
      {leading}
      <h1
        title={typeof title === "string" ? title : undefined}
        className="order-1 flex h-14 min-w-0 flex-1 items-center text-xl font-semibold text-gray-900"
      >
        <span ref={name} className="block max-w-full truncate">
          {title}
        </span>
      </h1>
      {hasActions && (
        <div
          ref={row}
          data-page-actions
          className={cx(
            "flex flex-wrap items-center gap-2",
            below ? "order-4 basis-full justify-end pt-3" : "order-2",
          )}
        >
          {scope}
          {actions}
        </div>
      )}
      <div ref={icons} className="order-3 flex h-14 items-center gap-2">
        {meta}
        <div className="flex items-center gap-1">{utilities}</div>
      </div>
      {subtitle && (
        <div className={cx("order-5 basis-full text-sm text-gray-400", below ? "pt-1" : "pt-3")}>{subtitle}</div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------- Segmented -- */

/** What "this one is selected" looks like, everywhere (the operator’s choice A,
 *  2026-12-30): a tint of the company's colour with its text in that colour.
 *
 *  The full accent used to say two things, "selected" and "press me". Finance
 *  had eleven orange surfaces on one screen, a filter with zero hits among them,
 *  and "New invoice" was the twelfth. The full accent is now the primary action
 *  and nothing else (plus the count badges, which are a signal by nature). */
export const SELECTED = "bg-accent-50 text-accent-700";

/** Mutually exclusive view/filter switch (Open|Completed|All, Month|Week|List).
 *  It was hand-written per screen with different padding each time.
 *
 *  `tabs` is for the one that says which PART of the page you are looking at
 *  (Outgoing, Incoming, Expenses). On a phone that is plain text in a row with
 *  the current one tinted, edge to edge, like the module's own sections in
 *  `ModuleNav`: a frame around the tabs weighed more than the list below it. */
export function Segmented<T extends string>({
  value,
  options,
  onChange,
  size = "md",
  tabs = false,
  ariaLabel,
  className,
}: {
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
  size?: "sm" | "md";
  tabs?: boolean;
  ariaLabel?: string;
  className?: string;
}) {
  const strip = useActiveInView<HTMLDivElement>([value, ...options.map((o) => o.label)].join("|"));
  return (
    <div
      ref={strip}
      role="tablist"
      aria-label={ariaLabel}
      className={cx(
        "inline-flex items-center gap-0.5 rounded-full bg-card-raised border border-border p-0.5",
        // Scrolls sideways rather than pushing its container (23-B). The text
        // scale switcher is four options and wants 395px; the settings column
        // on a 375px screen is 273. Nothing here can be dropped — every option
        // is a value someone has to be able to pick — so the strip moves under
        // the finger instead.
        "max-w-full overflow-x-auto no-scrollbar",
        // 4px above and below the pill on a phone, because the strip clips its
        // overflow and the 44px touch area reaches 4px past the 36px pill. And a
        // smaller radius, because the clip follows it: at `rounded-full` the
        // curve cut the touch area of whichever option stood at the end.
        "max-md:p-1 max-md:rounded-xl",
        tabs && TAB_STRIP,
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
              "inline-flex items-center justify-center rounded-full font-medium transition-colors whitespace-nowrap flex-shrink-0",
              "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
              size === "sm" ? "h-6 px-2.5 text-xs" : "h-7 px-3.5 text-sm",
              TOUCH_HIT,
              active ? SELECTED : "text-gray-500 hover:text-gray-900",
            )}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

/** A strip of tabs on a phone: no frame, no fill, edge to edge, and close to the
 *  list it belongs to.
 *
 *  ⚠️ `py-1` is load-bearing, not spacing. `overflow-x-auto` makes the strip a
 *  scroll container and CSS then clips the other axis too, so without those 4px
 *  the 44px touch area of a 36px pill is cut off at the edge. The `!` is there
 *  because `space-y-*` on the parent sets the same margin with more weight. */
export const TAB_STRIP =
  "max-md:-mx-4 max-md:!-mb-3 max-md:flex max-md:max-w-none max-md:rounded-none max-md:border-0 " +
  "max-md:bg-transparent max-md:px-2 max-md:py-1";

/* ----------------------------------------------------------- QuietSelect -- */

/** A choice that reads as text: the current answer and a small arrow.
 *
 *  For what a screen is ABOUT (which company, which folder) rather than what you
 *  do on it. The real `<select>` lies invisibly on top, so a phone opens its own
 *  picker and a keyboard and a screen reader find an ordinary field. */
export function QuietSelect({
  value,
  options,
  onChange,
  ariaLabel,
  className,
}: {
  value: string;
  options: { value: string; label: string }[];
  onChange: (value: string) => void;
  ariaLabel: string;
  className?: string;
}) {
  const current = options.find((o) => o.value === value);
  return (
    <span
      className={cx(
        "relative inline-flex h-9 min-w-0 items-center gap-0.5 rounded-lg text-sm text-gray-500",
        "focus-within:outline focus-within:outline-2 focus-within:outline-accent-500",
        className,
      )}
    >
      <span className="truncate">{current?.label ?? ""}</span>
      <Icon name="down" className="w-3.5 h-3.5" />
      <select
        aria-label={ariaLabel}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        // 44px for a finger. With a mouse no higher than it looks: in the mail
        // window it reached over the lines above and below, and a click on the
        // edge of "Cc" opened the list of senders.
        className="absolute inset-x-0 top-1/2 h-11 md:h-full w-full -translate-y-1/2 cursor-pointer opacity-0"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </span>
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
        TOUCH_HIT,
        active
          ? cx(SELECTED, "border-accent-200")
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

/** Clearance above a pinned toolbar, as PADDING on the section that contains the
 *  bar and never as a margin on the bar itself: an adjacent margin collapses with
 *  the section's own (`max(16, 12)` stays 16). A phone's bar is not pinned. */
export const TOOLBAR_CLEARANCE = "md:pt-3";

/** D60 for a page-level list: on a desktop the filters pin to the top while the
 *  page scrolls normally. A dashboard widget caps its own height instead, it must
 *  not stretch its row; here the list IS the page and an inner scroll box would
 *  waste the viewport it needs.
 *
 *  On a phone it is not a bar at all, just the place where the page's tabs stand.
 *  Pinned there it took 44px from every screenful of the list, and the filters
 *  that used to be in it are an icon in the header (2026-12-30).
 *
 *  - `md:-mx-6 md:px-6` reaches back into <main>'s padding so the opaque strip
 *    spans the full width and content passes beneath it, not beside it. The two
 *    numbers TRACK <main>'s own (`p-4 md:p-6`); a bleed larger than the padding
 *    makes the page scroll sideways.
 *  - `top-0`, because the page header scrolls away with the content (the operator,
 *    2026-08-02: "beim scrollen soll der header verschwinden").
 *
 *  A popover that opens near this bar must outrank it deliberately: same
 *  z-index loses on document order (the bar usually comes later). Menu z-40,
 *  its click-catcher z-30. */
export function StickyToolbar({ children }: { children: ReactNode }) {
  return (
    <div
      data-chrome="toolbar"
      className={cx(
        "md:sticky md:top-0 md:z-20 relative -mx-4 px-4 max-md:pt-1 md:-mx-6 md:px-6 md:py-3 md:space-y-2",
        "md:bg-surface md:border-b md:border-border",
      )}
    >
      {children}
    </div>
  );
}

/* ------------------------------------------------------------------ Sheet -- */

/** A panel that comes up from the bottom of a phone.
 *
 *  Everything that is needed now and then but not all the time lives in one of
 *  these: filters, the rest of the menu, the folders of the mail module. It
 *  closes with a tap beside it, with Escape, or by pulling it down.
 *
 *  Phones only. On a desktop the same content is part of the page or hangs off
 *  the control that opened it.
 *
 *  `role="dialog"` + `aria-modal` also tell the screen audit that covering the
 *  page is the point (measurement trap 8). Not a portal, for the reason `Modal`
 *  gives: the accent colour comes from the nearest `data-tenant` ancestor. */
export function Sheet({
  title,
  onClose,
  children,
  flush = false,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  /** No padding on the sides: the content is a list whose rows bring their own. */
  flush?: boolean;
}) {
  // The sheet stands on the keyboard, not behind it (MOB-MAIL): several of these
  // hold a search field.
  const box = useVisualViewport(true);
  const [pull, setPull] = useState(0);
  const from = useRef<number | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  function release() {
    const far = pull > 80;
    from.current = null;
    setPull(0);
    if (far) onClose();
  }

  return (
    <div className="fixed inset-0 z-50 !m-0" role="presentation">
      <div className="absolute inset-0 bg-black/50" onClick={onClose} aria-hidden />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={cx(
          "absolute inset-x-0 bottom-0 pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)] flex max-h-[85%] flex-col rounded-t-2xl border-t border-border bg-card shadow-overlay",
          pull === 0 && "transition-transform duration-200",
        )}
        style={{
          transform: pull ? `translateY(${pull}px)` : undefined,
          ...(box
            ? { bottom: Math.max(0, window.innerHeight - box.top - box.height), maxHeight: box.height * 0.9 }
            : {}),
        }}
      >
        <div
          className="touch-none flex-shrink-0 pt-2"
          onPointerDown={(e) => {
            if ((e.target as Element).closest("button")) return;
            from.current = e.clientY;
            e.currentTarget.setPointerCapture(e.pointerId);
          }}
          onPointerMove={(e) => {
            if (from.current !== null) setPull(Math.max(0, e.clientY - from.current));
          }}
          onPointerUp={release}
          onPointerCancel={release}
        >
          <span aria-hidden className="mx-auto block h-1 w-9 rounded-full bg-gray-300" />
          <div className="flex h-11 items-center justify-between gap-3 pl-4 pr-1.5">
            <h2 className="truncate text-base font-semibold text-gray-900">{title}</h2>
            <Button variant="ghost" onClick={onClose}>
              Done
            </Button>
          </div>
        </div>
        <div
          className={cx(
            "overflow-y-auto pb-[max(1rem,env(safe-area-inset-bottom))]",
            flush ? "" : "space-y-4 px-4 pt-1",
          )}
        >
          {children}
        </div>
      </div>
    </div>
  );
}

/** One line in a sheet that is a menu: an icon, a label, and maybe a count or a
 *  tick at the end. For callers that own their element (`<Link>`). */
export const SHEET_ROW =
  "flex w-full items-center gap-3 px-4 py-2.5 min-h-[48px] text-left text-base text-gray-800 " +
  "active:bg-card-raised hover:bg-card-raised transition-colors";

/* ------------------------------------------------------------ FilterSheet -- */

/** On a phone, the filters live in a sheet behind one icon in the header. On a
 *  desktop, nothing changes at all (D160, from the operator’s phone test of 23-B).
 *
 *  **The finding this answers is a sum, not an element.** Every filter chip on
 *  Finance passed contrast, size, touch and overflow on its own; there were
 *  simply SEVEN rows of them before the first invoice, so the first invoice was
 *  under the fold.
 *
 *  The trigger was a pill reading "Filters" on a row of its own until
 *  2026-12-30. An option that weighs a whole row is not an option any more, it
 *  is the page. It is an icon beside the search now, and it says with a dot and
 *  a number when something is being filtered, because a closed sheet must never
 *  hide that a list is not complete.
 *
 *  ⚠️ **The desktop must not change. That is the acceptance condition of this
 *  component.** Above `md` it returns its children and nothing else — no
 *  wrapper, nothing that can alter a flex row. The branch is on `useIsMobile()`
 *  rather than on CSS because the difference is one of ROLE: on a phone these
 *  controls are a modal dialog, on a desktop they are part of the page. */
export function FilterSheet({
  activeCount = 0,
  title = "Filters",
  children,
}: {
  /** How many filters are narrowing the list right now. */
  activeCount?: number;
  title?: string;
  children: ReactNode;
}) {
  const isMobile = useIsMobile();
  const { options } = useContext(PageHeaderSlots);
  const [open, setOpen] = useState(false);

  // Above md: the page as it always was. Deliberately not `<>{children}</>`
  // wrapped in anything — see the warning above.
  if (!isMobile) return <>{children}</>;

  const trigger = (
    <button
      type="button"
      onClick={() => setOpen(true)}
      aria-haspopup="dialog"
      aria-expanded={open}
      aria-label={activeCount > 0 ? `${title}, ${activeCount} active` : title}
      className={cx(ICON_BUTTON, activeCount > 0 && "text-accent-700")}
    >
      <span className="relative">
        <Icon name="filter" className="w-5 h-5" />
        {activeCount > 0 && (
          <span className="absolute -right-2 -top-1.5 h-4 min-w-4 rounded-full bg-accent-fill px-1 text-center text-xs font-semibold leading-4 text-accent-fg">
            {activeCount}
          </span>
        )}
      </span>
    </button>
  );

  return (
    <>
      {options ? createPortal(trigger, options) : trigger}
      {open && (
        <Sheet title={title} onClose={() => setOpen(false)}>
          {children}
        </Sheet>
      )}
    </>
  );
}

/* ------------------------------------------------------------------- Rows -- */

/** A list on a phone: rows from edge to edge with a hairline between them
 *  (2026-12-30).
 *
 *  Cards are for things you compare side by side. A phone shows one column, and
 *  there a card spends a border, a radius, 24px of padding and a gap on every
 *  entry to say what a line says for free. Finance showed four invoices per
 *  screen as cards and shows ten as rows.
 *
 *  Two lines, always in the same places: what it is in 16px on the left, the one
 *  thing you compare on the right; below that, in 14px and quieter, what you
 *  need to be sure it is the right one. */
export function RowList({
  children,
  className,
  label,
}: {
  children: ReactNode;
  className?: string;
  label?: string;
}) {
  return (
    <ul aria-label={label} className={cx("-mx-4 divide-y divide-border", className)}>
      {children}
    </ul>
  );
}

/** What a tappable row looks like. For a `<Link>` or a `<button>` in a
 *  `RowList`; the router stays out of this file. */
export const ROW =
  "flex w-full min-h-[60px] md:min-h-0 items-center gap-3 px-4 py-2 text-left " +
  "transition-colors hover:bg-card-raised active:bg-card-raised " +
  "focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent-500";

/** Words that are a control of their own, not part of a sentence: "Review PDF",
 *  "edit link". Small to look at, and still room for a thumb. */
export const TEXT_ACTION = cx("inline-flex items-center gap-1 text-xs text-accent-500 hover:underline", TOUCH_HIT);

/** The text in a row that has badges, an amount or buttons beside it
 *  (2026-12-31). The row itself gets `flex-wrap`, and what stands beside the text
 *  gets ONE element around it, so that it moves as one.
 *
 *  `flex-1` starts from a width of zero. As long as the neighbours fit there is
 *  nothing to wrap for, so the text gives way to them until "J…" is left of a
 *  guest's name. The list of users had that, an employee's documents, the overview
 *  of the rentals. Each time it was explained in a comment and mended in that one
 *  place, and then a phone showed it in the bookings. Starting from 14rem, what
 *  does not fit beside the text goes below it; where everything fits, the row looks
 *  the same as with `flex-1`. A list of short things may start from less
 *  (`min-w-0 grow basis-40`), never from nothing: `rowsThatWrap.test.ts`. */
export const ROW_LEAD = "min-w-0 grow basis-56";

/** The inside of a row. */
export function RowText({
  title,
  aside,
  sub,
  subAside,
  strong = false,
}: {
  title: ReactNode;
  /** Beside the title, on the right: an amount, a time. */
  aside?: ReactNode;
  sub?: ReactNode;
  subAside?: ReactNode;
  /** Something about this row is new or waiting. */
  strong?: boolean;
}) {
  return (
    <span className="min-w-0 flex-1">
      <span className="flex items-baseline gap-3">
        <span
          className={cx("min-w-0 flex-1 truncate text-base md:text-sm text-gray-900", strong ? "font-semibold" : "font-medium")}
        >
          {title}
        </span>
        {aside && <span className="flex-shrink-0 text-sm tabular-nums text-gray-700">{aside}</span>}
      </span>
      {(sub || subAside) && (
        <span className="flex items-center gap-3">
          <span className="min-w-0 flex-1 truncate text-sm md:text-xs text-gray-500">{sub}</span>
          {subAside && <span className="flex-shrink-0 text-xs text-gray-500">{subAside}</span>}
        </span>
      )}
    </span>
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
  quiet,
}: {
  label?: string;
  items: { label: string; onSelect: () => void }[];
  className?: string;
  /** Without the pill, for a trigger that stands in every row of a list. */
  quiet?: boolean;
}) {
  const [open, setOpen] = useState(false);
  // Placed on the SCREEN, not inside the row (MOB-MAIL): a list that scrolls
  // clips whatever hangs out of it, and the row somebody wants to act on is most
  // often the last one. Upwards where there is more room above.
  const [place, setPlace] = useState<CSSProperties>({});
  if (items.length === 0) return null;
  return (
    // `flex`: as an inline box the button stood on the text baseline, a few pixels
    // above the icons beside it.
    <div className={cx("relative flex", className)}>
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={label}
        onClick={(e) => {
          const box = e.currentTarget.getBoundingClientRect();
          const view = window.visualViewport;
          const below = (view ? view.offsetTop + view.height : window.innerHeight) - box.bottom;
          const upwards = below < items.length * 44 + 16 && box.top > below;
          setPlace({
            right: Math.max(8, document.documentElement.clientWidth - box.right),
            ...(upwards ? { bottom: window.innerHeight - box.top + 4 } : { top: box.bottom + 4 }),
          });
          setOpen((v) => !v);
        }}
        className={cx(
          "inline-flex items-center justify-center rounded-full px-3",
          quiet
            ? "text-gray-500 hover:text-gray-900"
            : "border border-border bg-card-raised text-gray-700 hover:text-gray-900",
          // `TOUCH_HIT`: a trigger that lives in a chrome band (MOB-1).
          TOUCH_HIT,
        )}
      >
        <Icon name="more" className="w-5 h-5" />
      </button>
      {open && (
        <>
          <div className={cx("fixed inset-0", MENU_BACKDROP_Z)} onClick={() => setOpen(false)} />
          <div
            role="menu"
            aria-label={label}
            style={place}
            className={cx(
              "fixed min-w-44 bg-card-raised border border-border rounded-lg",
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

/** A `RowList` that has not arrived yet: the same height per row, so nothing
 *  moves when it does. */
export function SkeletonRows({ rows = 8, className = "-mx-4" }: { rows?: number; className?: string }) {
  return (
    <div role="status" aria-label="Loading" className={cx("divide-y divide-border", className)}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="flex h-[60px] flex-col justify-center gap-2.5 px-4">
          <Skeleton className="h-3 w-2/5" />
          <Skeleton className={cx("h-2.5", i % 3 === 0 ? "w-3/5" : "w-4/5")} />
        </div>
      ))}
    </div>
  );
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
      <p className={cx(ROW_LEAD, "text-sm text-amber-800")}>
        Unsaved draft from{" "}
        {formatDateTime(savedAt.toISOString())}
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
