/* Appearance bootstrap — must run BEFORE the first paint.
 *
 * The account is the source of truth (users.theme / users.text_scale), but
 * /auth/me is a round trip away, and a light-theme user would spend it looking
 * at a dark screen that then snaps. So the last known preference is cached in
 * localStorage and applied here, synchronously. AuthContext reconciles it the
 * moment the real answer arrives.
 *
 * It lives in its own file rather than inline in index.html because of the CSP
 * added in the B/1 security round (SEC-A-06): `script-src 'self'` blocks inline
 * execution, and that is the directive doing the actual work — the access token
 * sits in localStorage, so one XSS is one session.
 *
 * The two alternatives were worse. A `'sha256-…'` in the CSP would have to be
 * recomputed by hand on every edit to this file, and getting it wrong fails
 * SILENTLY: the theme flash comes back and nothing says why. A nonce needs a
 * per-request value, which Caddy cannot inject into a static file.
 *
 * Loaded WITHOUT defer or async on purpose. It must still block, or it stops
 * doing the one job it has.
 *
 * Wrapped in try/catch because localStorage throws outright in a locked-down
 * browser profile, and an unreadable app is better than no app.
 */
(function () {
  try {
    var pref = JSON.parse(localStorage.getItem("bf2.appearance") || "{}");
    if (pref.theme === "light") {
      document.documentElement.dataset.theme = "light";
      // The strip with the clock, once the app is on a phone's home screen.
      document.querySelector('meta[name="theme-color"]').content = "#f2f5f8";
    }
    if (pref.text_scale) {
      document.documentElement.style.setProperty("--ui-scale", pref.text_scale / 100);
    }
  } catch (e) {}
})();
