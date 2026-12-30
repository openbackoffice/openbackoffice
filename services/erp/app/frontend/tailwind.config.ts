import type { Config } from "tailwindcss";
import plugin from "tailwindcss/plugin";
import { DESKTOP_QUERY, PHONE_QUERY } from "./src/lib/breakpoint";

/* OpenBackoffice — Tailwind theme.
 *
 * THE ONE RULE THAT EXPLAINS THIS FILE (Session 14-A):
 *   On a light theme Tailwind's numeric scale runs faint → strong as the number
 *   grows: `bg-red-50` is a pale chip, `text-red-700` is the readable label on
 *   it. Every ramp below keeps that SAME meaning in both themes:
 *
 *       50–300   surfaces and borders   (faint)
 *       400–900  text                   (strong)
 *
 * Why it matters: ~2000 hardcoded utilities were written against that reading.
 * Keeping the MEANING of the numbers fixed is what let a whole second theme
 * ship in 14-D without editing a single screen.
 *
 * WHAT CHANGED IN 14-D:
 *   Every value used to be a literal dark hex. Now every value is a CSS
 *   variable, and `frontend/src/styles/tokens.css` defines two sets of them —
 *   one under `:root` (dark), one under `[data-theme='light']`. One attribute
 *   on <html> repaints the entire app, exactly like `data-tenant` already did
 *   for the company accent.
 *
 *   The variables hold "R G B" triplets rather than hex so that Tailwind's
 *   opacity modifiers keep working: `bg-accent-50/40` and `bg-card/60` are both
 *   in use, and a bare `var(--x)` cannot take an alpha channel.
 *
 * DO NOT hand-edit the values — they are derived from stated contrast targets
 * by `scripts/build_theme_tokens.mjs`, which also verifies them. See
 * docs/design-system.md.
 */

/** A ramp whose ten steps live in `--c-<name>-<step>`. */
const ramp = (name: string) =>
  Object.fromEntries(
    [50, 100, 200, 300, 400, 500, 600, 700, 800, 900].map((step) => [
      step,
      `rgb(var(--c-${name}-${step}) / <alpha-value>)`,
    ]),
  ) as Record<number, string>;

/** A ramp plus the near-black/near-white ink that a solid fill of it carries. */
const rampWithInk = (name: string) => ({
  ...ramp(name),
  fg: `rgb(var(--c-${name}-fg) / <alpha-value>)`,
});

const token = (name: string) => `rgb(var(--${name}-rgb) / <alpha-value>)`;

/** Tenant-following accent.
 *
 *  Resolves through the `--accent*` variables, which `data-tenant` swaps per
 *  active company (its `accent_color`, NI-2) and `data-theme` swaps per
 *  theme. Components never name a company or a theme; they name `accent-*`.
 *
 *  `fill` vs the numbered steps is the 14-D split, and it is the one thing to
 *  understand here:
 *
 *    accent-fill   THE BRAND HUE AS A SURFACE, paired with `accent-fg` as its
 *                  ink. Dark: bright brand + near-black. Light: a deeper tone
 *                  + WHITE (FB1 — the bright fill measured fine but read as
 *                  weak on a white page). Primary buttons, badges, avatars.
 *    accent-500    the brand colour AS TEXT. Bright on dark, deep on light —
 *                  an orange is 1.95:1 on white and cannot be text there.
 *
 *  Getting these two the wrong way round gives you either an illegible label or
 *  a brown button, which is precisely what the split exists to prevent.
 */
const accent = {
  DEFAULT: token("accent"),
  50: token("accent-tint"),
  100: token("accent-tint"),
  200: token("accent-tint-border"),
  300: token("accent-tint-border"),
  400: token("accent-deep"),
  500: token("accent"),
  600: token("accent"),
  700: token("accent-hover"),
  800: token("accent-hover"),
  900: token("accent-hover"),
  fg: token("accent-fg"),
  deep: token("accent-deep"),
  fill: token("accent-fill"),
  "fill-hover": token("accent-fill-hover"),
};

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    /* Tailwind's own five, with one difference: `md` is not a width alone. A
       phone on its side stays below it, see src/lib/breakpoint.ts. */
    screens: {
      sm: "640px",
      md: { raw: DESKTOP_QUERY },
      lg: "1024px",
      xl: "1280px",
      "2xl": "1536px",
    },
    extend: {
      colors: {
        /* ---- Semantic surface tokens. Prefer these in new code. --------- */
        bg: token("bg"),
        surface: token("surface"),
        card: token("card"),
        "card-raised": token("card-raised"),
        border: token("border"),
        "border-strong": token("border-strong"),
        fg: {
          DEFAULT: token("fg"),
          secondary: token("fg-secondary"),
          muted: token("fg-muted"),
          subtle: token("fg-subtle"),
        },

        accent,

        /* ---- Neutrals. 50–300 are surfaces, 400–900 are text. ---------- */
        gray: rampWithInk("gray"),

        /* ---- Status hues. ------------------------------------------------
         * The badge idiom `bg-{hue}-50 text-{hue}-700 border-{hue}-200` renders
         * as a tinted chip with a readable label in BOTH themes — dark chip and
         * bright label on dark, pale chip and deep label on light.
         * `{hue}-fg` is the ink for a solid fill (`bg-red-600 text-red-fg`).
         */
        red: rampWithInk("red"),
        emerald: rampWithInk("emerald"),
        green: rampWithInk("green"),
        amber: rampWithInk("amber"),
        sky: rampWithInk("sky"),
        orange: rampWithInk("orange"),
        blue: rampWithInk("blue"),

        /* Calendar-layer and badge hues — the aggregated calendar needs one
           distinguishable colour per layer (birthday, task, absence, booking,
           checklist, holiday, Google). */
        pink: rampWithInk("pink"),
        rose: rampWithInk("rose"),
        violet: rampWithInk("violet"),
        purple: rampWithInk("purple"),
        lime: rampWithInk("lime"),
        cyan: rampWithInk("cyan"),
        teal: rampWithInk("teal"),
        fuchsia: rampWithInk("fuchsia"),
        yellow: rampWithInk("yellow"),
        /* slate / zinc / stone are the "neutral but not gray" tone (blocked
           bookings, inactive chips). */
        slate: rampWithInk("slate"),
        indigo: rampWithInk("indigo"),

        /* ---- Which company a row belongs to (TenantBadge, MailboxBadge). ----
         * ONE ramp since NI-2, not one per company. It resolves through
         * `--c-tenant-<step>`, and `lib/tenantAccent.ts` defines those per
         * `[data-tenant=<slug>]` from `tenants.accent_color` — so a badge says
         * `data-tenant={slug}` plus `bg-tenant-50 text-tenant-700
         * border-tenant-200`, and two companies side by side in a cross-tenant
         * list still differ. Until NI-2 these were two ramps named after two
         * companies, and a third company had no colour at all.
         *
         * For "the accent of whatever company is active", use `accent-*` —
         * the far commoner case.
         *
         * The Session-18 lesson still applies: these must name variables that
         * EXIST. An undefined custom property is not a build error; it is a
         * badge with no fill. tokens.css carries a default `--c-tenant-*` for
         * exactly that reason.
         */
        tenant: {
          50: "rgb(var(--c-tenant-50) / <alpha-value>)",
          100: "rgb(var(--c-tenant-100) / <alpha-value>)",
          200: "rgb(var(--c-tenant-200) / <alpha-value>)",
          300: "rgb(var(--c-tenant-300) / <alpha-value>)",
          400: "rgb(var(--c-tenant-400) / <alpha-value>)",
          500: "rgb(var(--c-tenant-500) / <alpha-value>)",
          600: "rgb(var(--c-tenant-600) / <alpha-value>)",
          700: "rgb(var(--c-tenant-700) / <alpha-value>)",
          800: "rgb(var(--c-tenant-800) / <alpha-value>)",
          900: "rgb(var(--c-tenant-900) / <alpha-value>)",
          fg: "rgb(var(--c-tenant-fg) / <alpha-value>)",
        },
      },

      /* ---- Type scale, clamped to the preset's measured band. -----------
       * Floor 12px, ceiling 48px, in REM — which is what makes the 14-D text
       * scale work: `<html>` carries `font-size: calc(100% * <scale>)`, so
       * every size here, and every rem-based padding and height around it,
       * grows together. a colleague’s 125% is one number, not a second scale.
       *
       * Never use an arbitrary size (`text-[11px]`): a px literal is the one
       * thing that would NOT grow with the setting.
       */
      fontSize: {
        xs: ["0.75rem", { lineHeight: "1rem" }], // 12 — the floor
        sm: ["0.875rem", { lineHeight: "1.25rem" }], // 14 — the workhorse
        base: ["1rem", { lineHeight: "1.5rem" }], // 16 — card titles
        lg: ["1.125rem", { lineHeight: "1.75rem", letterSpacing: "-0.025em" }], // 18
        xl: ["1.5rem", { lineHeight: "2rem", letterSpacing: "-0.025em" }], // 24
        "2xl": ["1.875rem", { lineHeight: "2.25rem", letterSpacing: "-0.02em" }], // 30
        "3xl": ["2.25rem", { lineHeight: "2.5rem", letterSpacing: "-0.02em" }], // 36
        "4xl": ["3rem", { lineHeight: "1", letterSpacing: "-0.02em" }], // 48 — the ceiling
      },

      /* Caps for lists that scroll inside their card instead of stretching the
         page (Session 14-B, D60). Tailwind stops at max-h-96 = 24rem, which is
         too short for a working list like the task board. */
      maxHeight: {
        "112": "28rem",
        "128": "32rem",
      },

      /* Base radius 0.625rem is the preset's --radius. */
      borderRadius: {
        sm: "0.375rem",
        DEFAULT: "0.5rem",
        md: "0.5rem",
        lg: "0.625rem",
        xl: "1rem",
        "2xl": "1.25rem",
        "3xl": "1.5rem",
      },

      /* Elevation is a variable now: a hairline ring on dark, where drop
         shadows are invisible, and a real shadow on light, where they are the
         conventional cue. Both are defined in tokens.css. */
      boxShadow: {
        card: "var(--shadow-card)",
        "card-hover": "var(--shadow-card-hover)",
        overlay: "var(--shadow-overlay)",
      },
    },
  },
  plugins: [
    // Tailwind withdraws its `max-*` variants, all of them, as soon as one
    // screen is more than a width. These are the ones in use, widest first as
    // Tailwind orders them, so that the narrower one wins on an element with two.
    plugin(({ addVariant }) => {
      addVariant("max-xl", "@media (max-width: 1279.98px)");
      addVariant("max-lg", "@media (max-width: 1023.98px)");
      addVariant("max-md", `@media ${PHONE_QUERY}`);
    }),
  ],
} satisfies Config;
