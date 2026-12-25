/**
 * Company accents at runtime (NI-2).
 *
 * Until NI-2 tokens.css carried one CSS block per company, keyed on two slugs
 * that were written into the generator. A company created in Settings had no
 * block and silently showed the default blue. Now each company's colour is a
 * column (`tenants.accent_color`), and this module writes the same blocks the
 * generator used to — same selectors, same derivation (`themeMath.js`, which
 * the generator imports too) — into one <style> element.
 *
 * Every company gets a block, including one WITHOUT a colour (it gets the
 * default accent). That is not redundancy: custom properties inherit, so a
 * colourless company's subtree inside a coloured one — a finance page scoped to
 * company B while company A is active — would otherwise show A's accent.
 */
import {
  DEFAULT_ACCENT,
  buildAccent,
  buildCompanyRamp,
  hexToRgb,
  type ThemeName,
} from "@/lib/themeMath";

export interface AccentTenant {
  name: string;
  accent_color: string | null;
  accent_color_deep: string | null;
}

const HEX = /^#[0-9a-f]{6}$/i;
/** Slugs are `[a-z0-9_]` since NI-2; anything else is skipped rather than
 *  interpolated into a selector. */
const SAFE_SLUG = /^[a-z0-9_-]+$/;

function pair(name: string, hex: string): string {
  const [r, g, b] = hexToRgb(hex);
  return `--${name}-rgb: ${r} ${g} ${b}; --${name}: ${hex};`;
}

/** The custom properties for one company in one theme. */
export function tenantVars(theme: ThemeName, t: AccentTenant): string {
  const bright = t.accent_color && HEX.test(t.accent_color) ? t.accent_color.toLowerCase() : null;
  const deep = t.accent_color_deep && HEX.test(t.accent_color_deep) ? t.accent_color_deep.toLowerCase() : undefined;
  const accent = bright
    ? buildAccent(theme, bright, deep)
    : buildAccent(theme, DEFAULT_ACCENT.bright, DEFAULT_ACCENT.deep);
  const ramp = bright
    ? buildCompanyRamp(theme, bright, deep)
    : buildCompanyRamp(theme, DEFAULT_ACCENT.bright, DEFAULT_ACCENT.deep);
  const lines = Object.entries(accent).map(([name, hex]) => pair(name, hex));
  for (const [step, hex] of Object.entries(ramp)) {
    const [r, g, b] = hexToRgb(hex);
    lines.push(`--c-tenant-${step}: ${r} ${g} ${b};`);
  }
  return lines.join(" ");
}

/** The whole stylesheet for a list of companies. Specificity as in tokens.css:
 *  dark on `[data-tenant]` (0,1,0), light one step above `:root[data-theme]`. */
export function tenantAccentCss(tenants: AccentTenant[]): string {
  const blocks: string[] = [];
  for (const t of tenants) {
    if (!SAFE_SLUG.test(t.name)) continue;
    const sel = `[data-tenant='${t.name}']`;
    blocks.push(`${sel} { ${tenantVars("dark", t)} }`);
    blocks.push(
      `:root[data-theme='light']${sel}, :root[data-theme='light'] ${sel} { ${tenantVars("light", t)} }`,
    );
  }
  return blocks.join("\n");
}
