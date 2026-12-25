import { describe, expect, it } from "vitest";
import { buildAccent, buildCompanyRamp, contrastHex, bindingBg } from "@/lib/themeMath";
import { tenantAccentCss, tenantVars } from "@/lib/tenantAccent";

/**
 * The gate for NI-2's "the bot nachher = vorher": the two company colours that
 * were baked into tokens.css until NI-2 must come out of the RUNTIME derivation
 * byte for byte. Expected values are copied from tokens.css at 41f8a58, the
 * last commit that generated them.
 */
const BLUE = { bright: "#00a7e1", deep: "#0474ba" };
const ORANGE = { bright: "#ffa630", deep: "#f17720" };

const OLD_ACCENTS = {
  dark_blue: {
    "accent-fill": "#00a7e1", "accent-fill-hover": "#41bdf5", "accent-fg": "#12141a", accent: "#00a7e1",
    "accent-hover": "#4fc0f5", "accent-deep": "#0d78be", "accent-tint": "#0c3649", "accent-tint-border": "#134b64",
  },
  dark_orange: {
    "accent-fill": "#ffa630", "accent-fill-hover": "#fec78c", "accent-fg": "#12141a", accent: "#ffa630",
    "accent-hover": "#fecb95", "accent-deep": "#f17720", "accent-tint": "#462a05", "accent-tint-border": "#603b08",
  },
  light_blue: {
    "accent-fill": "#007eaa", "accent-fill-hover": "#046d94", "accent-fg": "#ffffff", accent: "#006e97",
    "accent-hover": "#005d7f", "accent-deep": "#0695c9", "accent-tint": "#e7f6ff", "accent-tint-border": "#a8d9f4",
  },
  light_orange: {
    "accent-fill": "#a66702", "accent-fill-hover": "#915901", "accent-fg": "#ffffff", accent: "#925a03",
    "accent-hover": "#7c4b00", "accent-deep": "#c57a05", "accent-tint": "#fff1e3", "accent-tint-border": "#f1c99e",
  },
};

const OLD_RAMPS = {
  dark_blue: { 50: "#103343", 100: "#113a4d", 200: "#0d475f", 300: "#1c5a77", 400: "#0474ba", 500: "#00a7e1", 600: "#00a7e1", 700: "#abe1fe", 800: "#ccecff", 900: "#e9f6fe", fg: "#12141a" },
  dark_orange: { 50: "#41290b", 100: "#4b2e0a", 200: "#5c3703", 300: "#734912", 400: "#f17720", 500: "#ffa630", 600: "#ffa630", 700: "#ffce9b", 800: "#ffdfbf", 900: "#ffefde", fg: "#12141a" },
  light_blue: { 50: "#ebf7fe", 100: "#d6f0fe", 200: "#a9e0fe", 300: "#85c8eb", 400: "#0474ba", 500: "#00a7e1", 600: "#00a7e1", 700: "#004662", 800: "#003d56", 900: "#00354b", fg: "#14171c" },
  light_orange: { 50: "#fff3e7", 100: "#fee7cf", 200: "#fbce9f", 300: "#e7b279", 400: "#f17720", 500: "#ffa630", 600: "#ffa630", 700: "#5e3800", 800: "#533000", 900: "#482900", fg: "#14171c" },
};

describe("runtime accent = the accent tokens.css used to carry", () => {
  for (const theme of ["dark", "light"] as const) {
    for (const [label, c] of [["blue", BLUE], ["orange", ORANGE]] as const) {
      it(`${theme} ${label}: accent`, () => {
        expect(buildAccent(theme, c.bright, c.deep)).toEqual(OLD_ACCENTS[`${theme}_${label}`]);
      });
      it(`${theme} ${label}: badge ramp`, () => {
        expect(buildCompanyRamp(theme, c.bright, c.deep)).toEqual(OLD_RAMPS[`${theme}_${label}`]);
      });
    }
  }
});

describe("a colour picked in Settings still clears the floor", () => {
  // The case the old generator never met: its two inputs were hand-picked.
  for (const color of ["#1a237e", "#000000", "#ffeb3b", "#ffffff", "#808080"]) {
    for (const theme of ["dark", "light"] as const) {
      it(`${color} on ${theme}`, () => {
        const a = buildAccent(theme, color);
        expect(contrastHex(a.accent, bindingBg(theme))).toBeGreaterThanOrEqual(4.5);
        expect(contrastHex(a["accent-fg"], a["accent-fill"])).toBeGreaterThanOrEqual(4.5);
        const r = buildCompanyRamp(theme, color);
        expect(contrastHex(r[700], r[50])).toBeGreaterThanOrEqual(4.5);
      });
    }
  }
});

describe("tenantAccentCss", () => {
  it("writes a dark and a light block per company, same selectors as tokens.css had", () => {
    const css = tenantAccentCss([{ name: "acme", accent_color: "#FFA630", accent_color_deep: "#f17720" }]);
    expect(css).toContain("[data-tenant='acme'] { --accent-fill-rgb: 255 166 48; --accent-fill: #ffa630;");
    expect(css).toContain(":root[data-theme='light'][data-tenant='acme'], :root[data-theme='light'] [data-tenant='acme'] {");
    expect(css).toContain("--c-tenant-700: 255 206 155;");
  });

  it("gives a colourless company the default block, so it does not inherit another's", () => {
    const vars = tenantVars("dark", { name: "plain", accent_color: null, accent_color_deep: null });
    expect(vars).toContain("--accent: #00a7e1;");
  });

  it("never interpolates an unsafe slug into a selector", () => {
    const css = tenantAccentCss([{ name: "x'] body{display:none} [a='", accent_color: "#123456", accent_color_deep: null }]);
    expect(css).toBe("");
  });
});
