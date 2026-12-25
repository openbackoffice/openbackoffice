/**
 * The colour derivation behind every token — shared by the build script and the
 * running app (NI-2).
 *
 * Until NI-2 this lived only in `scripts/build_theme_tokens.mjs`, and the two
 * company accents were baked into tokens.css as one CSS block per hard-coded
 * slug. A company created in the UI had no block, so it fell back to the
 * default blue. Now the script imports THIS file for the static tokens, and
 * `lib/tenantAccent.ts` calls the same functions at runtime for whatever colour
 * a company was given. One derivation, two callers — so a runtime accent obeys
 * exactly the contrast targets the generated ones do.
 *
 * Plain JavaScript (with `themeMath.d.ts` beside it) because the build script
 * runs under bare Node, which cannot import TypeScript. No dependencies.
 *
 * Colour maths is OKLCH (perceptually even lightness) plus WCAG 2.1 relative
 * luminance for the contrast itself.
 */

/* ─────────────────────────────────────────────────────────── colour maths ── */

export const clamp01 = (x) => Math.min(1, Math.max(0, x));

const srgbToLin = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const linToSrgb = (c) => (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055);

export function hexToRgb(hex) {
  const h = hex.replace("#", "");
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
}

export const rgbToHex = (rgb) =>
  "#" + rgb.map((v) => Math.round(v).toString(16).padStart(2, "0")).join("");

/** WCAG 2.1 relative luminance from 0–255 sRGB. */
export function luminance(rgb) {
  const [r, g, b] = rgb.map((v) => srgbToLin(v / 255));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a, b) {
  const [l1, l2] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (l1 + 0.05) / (l2 + 0.05);
}

export const contrastHex = (a, b) => contrast(hexToRgb(a), hexToRgb(b));

/* OKLab ⇄ linear sRGB — Björn Ottosson's matrices. */
function oklabToLinear(L, a, b) {
  const l_ = L + 0.3963377774 * a + 0.2158037573 * b;
  const m_ = L - 0.1055613458 * a - 0.0638541728 * b;
  const s_ = L - 0.0894841775 * a - 1.291485548 * b;
  const [l, m, s] = [l_ ** 3, m_ ** 3, s_ ** 3];
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
}

function linearToOklab(r, g, b) {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}

export function hexToOklch(hex) {
  const [r, g, b] = hexToRgb(hex).map((v) => srgbToLin(v / 255));
  const [L, a, bb] = linearToOklab(r, g, b);
  return { L, C: Math.hypot(a, bb), h: (Math.atan2(bb, a) * 180) / Math.PI };
}

/**
 * OKLCH → hex, reducing chroma until the colour fits in sRGB.
 *
 * Clamping the channels instead would shift the hue (a clipped blue turns
 * violet), and hue drift across a ramp is exactly what makes a generated
 * palette look wrong even when every number passes.
 */
export function oklchToHex(L, C, h) {
  const rad = (h * Math.PI) / 180;
  for (let c = C; c >= 0; c -= 0.002) {
    const lin = oklabToLinear(L, c * Math.cos(rad), c * Math.sin(rad));
    if (lin.every((v) => v >= -0.0005 && v <= 1.0005)) {
      return rgbToHex(lin.map((v) => linToSrgb(clamp01(v)) * 255));
    }
  }
  const lin = oklabToLinear(L, 0, 0);
  return rgbToHex(lin.map((v) => linToSrgb(clamp01(v)) * 255));
}

/**
 * The OKLCH lightness whose colour hits `target` contrast against `bgHex`.
 *
 * Contrast is monotone in lightness on each side of the background, so a plain
 * bisection is exact enough; `dir` says which side to search. Returns the best
 * achievable value when the target is out of reach.
 */
export function solveLightness(hue, chroma, bgHex, target, dir) {
  let lo = dir === "lighter" ? hexToOklch(bgHex).L : 0;
  let hi = dir === "lighter" ? 1 : hexToOklch(bgHex).L;
  let best = null;
  for (let i = 0; i < 40; i++) {
    const mid = (lo + hi) / 2;
    const hex = oklchToHex(mid, chroma, hue);
    const ratio = contrastHex(hex, bgHex);
    if (best === null || Math.abs(ratio - target) < Math.abs(best.ratio - target)) best = { L: mid, hex, ratio };
    if (dir === "lighter") ratio < target ? (lo = mid) : (hi = mid);
    else ratio < target ? (hi = mid) : (lo = mid);
  }
  return best;
}

/* ────────────────────────────────────────────────────────────── the themes ── */

/**
 * Surfaces are the only hand-picked values — everything else is derived from
 * them. Rationale for each (14-D, a colleague’s readability report, FB1) is in
 * scripts/build_theme_tokens.mjs and docs/design-system.md.
 */
export const THEMES = {
  dark: {
    dir: "lighter", // text is lighter than its background
    surfaces: {
      bg: "#16181d",
      surface: "#1b1e24",
      card: "#23262d",
      "card-raised": "#292d35",
      border: "#3a3f4a",
      "border-strong": "#4a5060",
    },
    // gray-100: the lightest surface that ever carries text, and therefore the
    // one that decides how far the whole ladder can be lifted — the default
    // blue #00A7E1 measures 4.60:1 here and 4.39:1 one step lighter.
    hover: "#2f333b",
    fg: "#f5f5f5",
    ink: "#12141a", // label on a bright fill
    tintDelta: { 50: 0.035, 100: 0.062, 200: 0.105, 300: 0.175 },
    tintChroma: { 50: 0.35, 100: 0.4, 200: 0.5, 300: 0.55 },
    shadow: {
      card: "0 0 0 1px var(--border)",
      "card-hover": "0 0 0 1px var(--border-strong)",
      overlay: "0 16px 48px -12px rgba(0,0,0,0.7), 0 0 0 1px var(--border)",
    },
  },
  light: {
    dir: "darker",
    surfaces: {
      bg: "#e9edf2",
      surface: "#f2f5f8",
      card: "#ffffff",
      "card-raised": "#f4f7fa",
      border: "#dee3ea",
      "border-strong": "#c3cbd6",
    },
    hover: "#eaeef3",
    fg: "#14171c",
    ink: "#ffffff",
    tintDelta: { 50: -0.03, 100: -0.06, 200: -0.12, 300: -0.2 },
    tintChroma: { 50: 0.3, 100: 0.38, 200: 0.5, 300: 0.6 },
    shadow: {
      card: "0 1px 2px rgba(16,24,40,0.06), 0 0 0 1px var(--border)",
      "card-hover": "0 2px 8px rgba(16,24,40,0.10), 0 0 0 1px var(--border-strong)",
      overlay: "0 16px 48px -12px rgba(16,24,40,0.28), 0 0 0 1px var(--border)",
    },
  },
};

/**
 * The contrast a text step has to reach, measured against the WORST surface it
 * can legally appear on (see `bindingBg`). 400 is the faint end at 5.0:1.
 */
export const TEXT_LADDER = { 400: 5.0, 500: 6.2, 600: 7.4, 700: 8.6, 800: 9.8, 900: 11.0 };

/** The accent an installation without any company colour shows. */
export const DEFAULT_ACCENT = { bright: "#00a7e1", deep: "#0474ba" };

/* ──────────────────────────────────────────────────────────── derivation ── */

/**
 * The background a step must be legible on: the worst of raised panel, hover
 * surface and any extras (a hue's own chip). Deriving against the worst is what
 * makes a single ladder safe everywhere.
 */
export function bindingBg(theme, extras = []) {
  const t = THEMES[theme];
  const candidates = [t.surfaces["card-raised"], t.hover, ...extras];
  const worst = candidates.reduce((acc, hex) => {
    const l = luminance(hexToRgb(hex));
    if (acc === null) return { hex, l };
    return t.dir === "lighter" ? (l > acc.l ? { hex, l } : acc) : l < acc.l ? { hex, l } : acc;
  }, null);
  return worst.hex;
}

/** A 50–900 + fg ramp from one seed colour. `pin` overrides steps verbatim. */
export function buildRamp(theme, seedHex, pin = null) {
  const t = THEMES[theme];
  const seed = hexToOklch(seedHex);
  const cardL = hexToOklch(t.surfaces.card).L;
  const ramp = {};

  // 50–300: tinted surfaces and borders, stepped away from the card.
  for (const step of [50, 100, 200, 300]) {
    ramp[step] = oklchToHex(clamp01(cardL + t.tintDelta[step]), seed.C * t.tintChroma[step], seed.h);
  }

  // 400–900: text, each on the worst background it can meet — including this
  // hue's own chip, which is the pairing the badge idiom actually renders.
  const bg = bindingBg(theme, [ramp[50], ramp[100]]);
  for (const [step, target] of Object.entries(TEXT_LADDER)) {
    ramp[step] = solveLightness(seed.h, seed.C, bg, target, t.dir).hex;
  }

  if (pin) Object.assign(ramp, pin);

  // The ink on a solid fill of this hue (`bg-red-600 text-red-fg`).
  const fill = ramp[600];
  ramp.fg = contrastHex(t.ink, fill) >= contrastHex(t.fg, fill) ? t.ink : t.fg;
  return ramp;
}

/**
 * The second brand tone when a company has only one colour: the same hue, a
 * step deeper. Used for graphics and the badge's 400 mark, never as text.
 */
export function deriveDeep(bright) {
  const s = hexToOklch(bright);
  return oklchToHex(clamp01(s.L - 0.12), s.C, s.h);
}

/**
 * A company accent for one theme — see the long note in
 * scripts/build_theme_tokens.mjs on why the accent is TWO things (the fill and
 * the text tone) since 14-D.
 *
 * Dark keeps the brand colour verbatim as fill and text WHERE IT CLEARS THE
 * FLOOR. Before NI-2 both inputs were hand-picked brand colours that happened
 * to clear it; a colour chosen in a settings screen may not (a navy is 1.8:1 on
 * the dark card), so the guard lifts it until it does. For a colour that
 * already passed, the guard is a no-op and the output is byte-identical to
 * what the build produced before.
 */
export function buildAccent(theme, bright, deep = deriveDeep(bright)) {
  const t = THEMES[theme];
  const cardL = hexToOklch(t.surfaces.card).L;
  const seed = hexToOklch(bright);

  if (theme === "dark") {
    const ink = "#12141a";
    const textBg = bindingBg(theme);
    // 4.6 rather than 4.5: a hair of margin against rounding, as on light.
    const asText =
      contrastHex(bright, textBg) >= 4.5 ? bright : solveLightness(seed.h, seed.C, textBg, 4.6, "lighter").hex;
    const asFill =
      contrastHex(ink, bright) >= 4.5 ? bright : solveLightness(seed.h, seed.C, ink, 4.6, "lighter").hex;
    const fillSeed = hexToOklch(asFill);
    const textSeed = hexToOklch(asText);
    return {
      "accent-fill": asFill,
      "accent-fill-hover": oklchToHex(clamp01(fillSeed.L + 0.07), fillSeed.C * 0.95, fillSeed.h),
      "accent-fg": ink,
      accent: asText,
      "accent-hover": oklchToHex(Math.min(1, textSeed.L + 0.08), textSeed.C * 0.9, textSeed.h),
      // Graphics tone: the brand's deep colour, lifted only if the card no
      // longer supports 3.2:1 under it.
      "accent-deep":
        contrastHex(deep, t.surfaces.card) >= 3.2
          ? deep
          : solveLightness(hexToOklch(deep).h, hexToOklch(deep).C, t.surfaces.card, 3.2, "lighter").hex,
      "accent-tint": oklchToHex(clamp01(cardL + 0.045), seed.C * 0.4, seed.h),
      "accent-tint-border": oklchToHex(clamp01(cardL + 0.12), seed.C * 0.5, seed.h),
    };
  }

  // Light: a fill dark enough for WHITE ink (FB1), text tones solved against
  // the worst light surface.
  const fillBg = solveLightness(seed.h, seed.C, "#ffffff", 4.6, "darker").hex;
  const fillHover = solveLightness(seed.h, seed.C, "#ffffff", 5.8, "darker").hex;
  const bg = bindingBg(theme);
  return {
    "accent-fill": fillBg,
    "accent-fill-hover": fillHover,
    "accent-fg": "#ffffff",
    accent: solveLightness(seed.h, seed.C, bg, 4.9, "darker").hex,
    "accent-hover": solveLightness(seed.h, seed.C, bg, 6.3, "darker").hex,
    "accent-deep": solveLightness(seed.h, seed.C, t.surfaces.card, 3.4, "darker").hex,
    "accent-tint": oklchToHex(clamp01(cardL - 0.035), seed.C * 0.3, seed.h),
    "accent-tint-border": oklchToHex(clamp01(cardL - 0.14), seed.C * 0.45, seed.h),
  };
}

/**
 * The identity ramp behind a company badge (`bg-tenant-50 text-tenant-700
 * border-tenant-200` under `data-tenant`). 400–600 are pinned to the brand
 * colours — identity marks, never text; the 700 label is derived.
 */
export function buildCompanyRamp(theme, bright, deep = deriveDeep(bright)) {
  return buildRamp(theme, bright, { 400: deep, 500: bright, 600: bright });
}
