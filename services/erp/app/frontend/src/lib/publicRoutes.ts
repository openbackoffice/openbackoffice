/**
 * The routes that render WITHOUT a session, in one place.
 *
 * They existed as a list in App.tsx and as an assumption everywhere else, and the
 * assumption was wrong in one spot: `AuthContext` bootstraps by calling
 * `/auth/me` whenever an `access_token` sits in localStorage, and `api`'s 401
 * interceptor hard-navigates to /login when the refresh fails. So a browser that
 * was EVER signed in to the ERP — with a session that has since died — got
 * bounced to the login page while opening a magic link, before the public page
 * could render.
 *
 * That is not a hypothetical: the operator hit it on the first click-through of Session
 * 26 (the second attempt worked, because by then he had signed in again). It is
 * older than that session and applies to every /self and /kiosk link since 4f.
 * The people it hurts most are the ones the feature is for: since FB6 employees
 * can have logins, so an employee opening their own onboarding link on a shared
 * office tablet is exactly the case where a stale token is likely.
 *
 * Kept as PREFIXES rather than patterns because every entry is either exact or
 * "/prefix/{opaque token}", and a token is not worth a route matcher.
 */
const PUBLIC_PREFIXES = [
  "/login",
  "/forgot-password",
  "/reset-password",
  "/kiosk/",
  "/self/",
  "/r/",
  // GS-BTC. The guest's Bitcoin pay page for a stay, sent in the booking
  // confirmation. Same argument as the receipt: the guest has no session, but
  // the team member checking the link from their own browser may hold a dead one.
  "/pay/",
  // MK-2 Teil B. The newsletter unsubscribe link, and the entry most likely to
  // be opened by a browser that HAS a dead ERP session: it is the operator’s own
  // browser doing the visual check, and it is anyone on the team who is also a
  // subscriber. Missing here, they get bounced to /login while trying to
  // unsubscribe. `test_b2` covers it as a unit test rather than leaving it to a
  // click-through, so it survives a session where the visual check is skipped.
  "/unsubscribe/",
  // MK-4. The preference page, and it inherits the whole argument above rather
  // than merely resembling it: same mail, same footer, same token, one line
  // higher. Whoever adds a public page and forgets this list ships a link that
  // works perfectly for strangers and fails for the only person who will click
  // it before the newsletter goes out.
  "/preferences/",
  // HK-1. The housekeeping list of a stay, opened from the QR on the week
  // sheet. Most likely scanned by a team member whose browser holds a dead
  // session, which is exactly the case this list exists for.
  "/hk/",
  // NI-2 b. The first-run wizard of an EMPTY installation. Nobody can hold a
  // valid session there yet, but a browser that was signed in to a previous
  // installation at the same address still carries a dead token, and would be
  // bounced to /login, which would send it straight back here.
  "/setup",
] as const;

export function isPublicPath(pathname: string): boolean {
  return PUBLIC_PREFIXES.some(
    (prefix) =>
      prefix.endsWith("/") ? pathname.startsWith(prefix) : pathname === prefix,
  );
}
