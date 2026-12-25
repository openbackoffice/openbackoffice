import { lazy, Suspense, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import GlobalSearch from "@/components/GlobalSearch";
import NotificationBell from "@/components/NotificationBell";
import { ICON_BUTTON, MENU_BACKDROP_Z, MENU_ITEM, MENU_Z, cx } from "@/components/ui";
import { topicForPath } from "@/lib/help-content";
import { initials } from "@/lib/userFormat";
import { useAuth } from "@/contexts/AuthContext";

// Lazy: the composer carries a canvas editor nobody loads on a normal visit,
// and the app shell is the one bundle every route pays for.
const ScreenshotComposer = lazy(
  () => import("@/components/collaboration/ScreenshotComposer"),
);

/** What the app shell adds to every page header (Session 23-B, D155).
 *
 *  Session 23-A put these in an `AppHeader` of their own — a thin strip above
 *  the content. the operator found the result in the light theme: that strip and the
 *  page's own title bar sat directly on top of each other in the same role, and
 *  on dark `--bg` and `--surface` are close enough that the seam had hidden it
 *  through a full audit. The strip is gone; these two moved into `PageHeader`,
 *  which is what "der bisherige header-balken" meant.
 *
 *  They arrive there as context nodes rather than imports, because `PageHeader`
 *  lives in the primitives and those stay free of the router, react-query and
 *  the auth context. */

export function NavBurger({ onOpen, show }: { onOpen: () => void; show: boolean }) {
  // `show` is a PROP, not `md:hidden` (changed 2026-08-02). The sidebar now
  // un-docks for a reason CSS cannot see — the menu not fitting the viewport
  // height — and a burger hidden by a media query while the sidebar is off
  // canvas leaves no way to open it at all. That is exactly what the first
  // attempt did, and the measurement caught it: aside in drawer mode, burger
  // `display: none`, menu unreachable. One source of truth for the mode.
  if (!show) return null;
  return (
    <button
      type="button"
      onClick={onOpen}
      aria-label="Open menu"
      // `-ml-1` pulls the button's padding back so the glyph lines up with the
      // title beneath it rather than with the tap target's edge.
      className={cx(ICON_BUTTON, "-ml-1")}
    >
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth={1.5}
        strokeLinecap="round"
        className="w-5 h-5"
        aria-hidden="true"
      >
        <path d="M4 7h16M4 12h16M4 17h16" />
      </svg>
    </button>
  );
}

/** Capture a screenshot, mark it up, post it to a channel (Session 23-X).
 *
 *  It sits here rather than inside the Streams module because the screen worth
 *  reporting is never the Streams screen. the operator asked for it to be reachable
 *  from anywhere, and "anywhere" in this app is the page header — the one strip
 *  every route renders since D155.
 *
 *  Gated on `collaboration:manage`, the same right the underlying endpoint
 *  checks. Hiding it is a courtesy, not the permission (nav.ts states the rule);
 *  the point of hiding it is that a reader-only account should not be offered a
 *  button that answers 403. */
function ReportButton() {
  const { can } = useAuth();
  const [open, setOpen] = useState(false);
  if (!can("collaboration", "manage")) return null;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Report a bug or an idea with a screenshot"
        title="Report something"
        className={ICON_BUTTON}
      >
        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth={1.5}
          strokeLinecap="round"
          strokeLinejoin="round"
          className="w-5 h-5"
          aria-hidden="true"
        >
          {/* A camera with a spark: the action is "capture", the subject is
              "something worth saying". */}
          <path d="M3 8.5A1.5 1.5 0 0 1 4.5 7h2L8 5h5l1.5 2h2A1.5 1.5 0 0 1 18 8.5v8a1.5 1.5 0 0 1-1.5 1.5h-12A1.5 1.5 0 0 1 3 16.5z" />
          <circle cx="10.5" cy="12" r="2.75" />
          <path d="M19 3.5v3M17.5 5h3" />
        </svg>
      </button>
      {open && (
        <Suspense fallback={null}>
          <ScreenshotComposer onClose={() => setOpen(false)} />
        </Suspense>
      )}
    </>
  );
}

/** The account menu (FB6) — avatar, profile, settings, log out.
 *
 *  the operator: "settings kann hinter den account-icon verschwinden, führt eh schon
 *  da rein." It did lead there: the avatar in the sidebar footer linked to
 *  `/settings/profile` while a separate Settings entry sat in the nav, so the
 *  same destination had two doors and one of them cost a permanent menu row.
 *
 *  ⚠️ **Settings is not hideable from here and must never become so.** It is
 *  where modules are granted; an admin who stripped their own modules gets them
 *  back through this menu (`nav.ts` → `UNHIDEABLE_PATHS`). That is why it lives
 *  in the account menu rather than as a hideable nav entry — the escape hatch
 *  survives every setting a user can reach.
 *
 *  Own implementation rather than `OverflowMenu`: this menu is DESTINATIONS,
 *  and destinations want real links, which the primitive deliberately cannot
 *  provide (§5 keeps the router out of `components/ui`). It borrows the layering
 *  constants and `MENU_ITEM` from there, exactly as the contact list does. */
function AccountMenu({ helpTopic }: { helpTopic: string }) {
  const { user, logout } = useAuth();
  const [open, setOpen] = useState(false);

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={user ? `${user.name}, account menu` : "Account menu"}
        title={user?.name ?? "Account"}
        className={ICON_BUTTON}
      >
        {user?.avatar_url ? (
          <img src={user.avatar_url} alt="" className="w-8 h-8 rounded-full object-cover" />
        ) : (
          <span className="w-8 h-8 rounded-full bg-accent-fill flex items-center justify-center text-xs font-semibold text-accent-fg">
            {user ? initials(user.name) : "?"}
          </span>
        )}
      </button>

      {open && (
        <>
          {/* Above the page so a click anywhere dismisses, below the menu so the
              entries stay clickable (the layering rule from 23-D). */}
          <div
            className={`fixed inset-0 ${MENU_BACKDROP_Z}`}
            onClick={() => setOpen(false)}
            aria-hidden
          />
          <div
            role="menu"
            className={`absolute right-0 top-full mt-1 w-56 rounded-lg border border-border bg-card shadow-overlay py-1 ${MENU_Z}`}
          >
            <div className="px-3 py-2 border-b border-border">
              <p className="text-sm font-medium text-gray-900 truncate">{user?.name}</p>
              <p className="text-xs text-gray-400 truncate">{user?.email}</p>
            </div>
            {/* "Profile" and "Settings" were BOTH here and both landed on the
                same screen — `/settings` redirects to `/settings/profile`, so
                the second entry was a different word for the first door
                (the operator, FB6). What is actually behind Settings for an admin is
                the admin area, so that is what the entry says and where it
                goes; for everybody else Settings IS the profile, and one entry
                is the honest number.

                The escape hatch survives either way: an admin who strips their
                own modules still reaches the admin area from here, and every
                account reaches its profile. */}
            <Link to="/settings/profile" className={MENU_ITEM} onClick={() => setOpen(false)}>
              Profile
            </Link>
            {user?.role === "admin" && (
              <Link to="/settings/users" className={MENU_ITEM} onClick={() => setOpen(false)}>
                Administration
              </Link>
            )}
            {/* Both moved in here on the operator’s request ("edit layout und help kann
                auch in dieses menu"). Edit layout carries its intent as a query
                parameter because the editor is state on the dashboard, and this
                menu is reachable from every screen. */}
            <Link to="/?edit=1" className={MENU_ITEM} onClick={() => setOpen(false)}>
              Edit layout
            </Link>
            <Link
              to={`/help?topic=${helpTopic}`}
              className={MENU_ITEM}
              onClick={() => setOpen(false)}
            >
              Help
            </Link>
            <button
              type="button"
              className={MENU_ITEM}
              onClick={() => {
                setOpen(false);
                logout();
              }}
            >
              Log out
            </button>
          </div>
        </>
      )}
    </div>
  );
}

export default function HeaderUtilities() {
  const location = useLocation();
  // Context-sensitive: the `?` opens help for the module you are standing in
  // (the operator 2026-08-01). Falling back to Getting started rather than to a table
  // of contents, because a reader who pressed `?` on an unmapped screen still
  // wants an answer.
  const topic = topicForPath(location.pathname);

  return (
    <>
      <GlobalSearch />
      <ReportButton />
      <NotificationBell />
      {/* The `?` icon that stood here moved into the account menu (the operator,
          FB6). It stays CONTEXT-SENSITIVE — the menu is handed the topic for
          the route the reader is standing on, so "Help" still opens the page
          about THIS screen and not a table of contents. One icon fewer in a
          strip whose whole point this session was to shorten. */}
      <AccountMenu helpTopic={topic} />
    </>
  );
}
