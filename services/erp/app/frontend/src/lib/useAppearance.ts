/**
 * Theme and text size (Session 14-D).
 *
 * a colleague, testing the staging box, could not comfortably read the app. The
 * answer was three things — a light theme, a bigger default text size, and a
 * gentler dark grey behind the text — and the first two are per-user settings,
 * because the operator and a colleague do not need the same screen.
 *
 * HOW IT APPLIES
 * Both settings are one attribute / one custom property on <html>:
 *
 *     <html data-theme="light" style="--ui-scale: 1.5">
 *
 * `styles/tokens.css` redefines every colour under `[data-theme='light']`, and
 * `index.css` computes the root font size from `--ui-scale`. Because every
 * dimension in this app is in rem, that one number grows type, padding, control
 * heights and radii together — it is a zoom, not a font swap, which is why no
 * screen had to be re-laid-out for it.
 *
 * No component subscribes to either value. Same mechanism as `useTenantTheme`,
 * for the same reason: a repaint through CSS variables costs nothing, a
 * re-render of every screen on a theme switch costs a visible stutter.
 *
 * It is applied from `AuthProvider` rather than from `Layout`, because the
 * screens that most need to be readable are the ones OUTSIDE the app shell —
 * the login page, the password reset, the public self-service form an employee
 * opens from a magic link. Those never mount `Layout`.
 *
 * WHY localStorage IS WRITTEN HERE TOO
 * The account is the source of truth. But it takes a round trip to learn, and
 * on a slow LAN a light-theme user would spend that trip looking at a dark
 * screen. index.html reads this cache synchronously before the first paint;
 * this function keeps it honest.
 *
 * Which means it must only ever be called with a REAL user's settings. Calling
 * it with the defaults while /auth/me is still in flight overwrites the cache
 * with dark/125 and reintroduces the flash it exists to prevent — see the guard
 * in AuthProvider.
 */

import { useEffect, useState } from "react";

export type Theme = "dark" | "light";
export type TextScale = 100 | 115 | 125 | 150;

export const TEXT_SCALES: TextScale[] = [100, 115, 125, 150];

/** Same defaults as the `users` columns — see migration a1c7f4e60b28. */
export const APPEARANCE_DEFAULTS: { theme: Theme; text_scale: TextScale } = {
  theme: "dark",
  text_scale: 125,
};

const CACHE_KEY = "bf2.appearance";

/** The colour the browser paints around the app (address bar, overscroll), and
 *  the strip with the clock once it is on a home screen. The page's own surface
 *  (`--surface`), so that no seam shows above the header. */
const SHELL_COLOR: Record<Theme, string> = { dark: "#1b1e24", light: "#f2f5f8" };

export function applyAppearance(theme: Theme, textScale: number): void {
  const root = document.documentElement;

  if (theme === "light") root.dataset.theme = "light";
  else delete root.dataset.theme; // dark is the bare :root, see tokens.css

  root.style.setProperty("--ui-scale", String(textScale / 100));

  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", SHELL_COLOR[theme]);

  try {
    localStorage.setItem(CACHE_KEY, JSON.stringify({ theme, text_scale: textScale }));
  } catch {
    /* A locked-down profile just loses the pre-paint cache, not the setting. */
  }
}

/**
 * The theme that is ACTUALLY on screen right now.
 *
 * Not `user.theme`. The two agree once /auth/me has answered, and differ in the
 * two places where it matters most:
 *
 *   · the login screen, where there is no user at all — index.html has already
 *     applied the cached preference before the first paint, so `<html>` knows
 *     the answer while React does not;
 *   · the first moments of a session, before /auth/me returns.
 *
 * Reading the attribute makes those cases correct for free, and it means the
 * one place that decides what "light" means is `applyAppearance` above.
 *
 * The observer is not decoration: the theme changes while the app is mounted
 * (Settings → Appearance), and `applyAppearance` deliberately does not
 * re-render anything — it repaints through CSS variables. An image `src` is not
 * a CSS variable, so this is the subscription that would otherwise be missing.
 */
export function useAppliedTheme(): Theme {
  const read = (): Theme =>
    document.documentElement.dataset.theme === "light" ? "light" : "dark";
  const [theme, setTheme] = useState<Theme>(read);

  useEffect(() => {
    // Sync once on mount as well: between the module evaluating and the effect
    // running, AuthProvider may already have applied the real account setting.
    setTheme(read());
    const observer = new MutationObserver(() => setTheme(read()));
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => observer.disconnect();
  }, []);

  return theme;
}

// The app logo per theme used to be a constant here (a company mark compiled
// into the bundle). Since NI-2 it is the installation's own, uploaded in
// Settings → Instance: `useInstanceBranding().logoFor(theme)`. The one lesson
// that constant carried still holds — the sidebar and the login page read the
// SAME function, so they cannot show different marks (the operator, 2026-08-02: the
// login screen shipped the dark mark on a light page for five days).

/** Human labels for the size ladder. */
export const TEXT_SCALE_LABELS: Record<TextScale, string> = {
  100: "Standard",
  115: "Large",
  125: "Larger",
  150: "Largest",
};
