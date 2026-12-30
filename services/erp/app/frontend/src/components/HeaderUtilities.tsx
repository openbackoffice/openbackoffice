import { lazy, Suspense, useState } from "react";
import { Link } from "react-router-dom";
import Avatar from "@/components/Avatar";
import GlobalSearch from "@/components/GlobalSearch";
import Icon from "@/components/Icon";
import NotificationBell from "@/components/NotificationBell";
import { ICON_BUTTON, MENU_BACKDROP_Z, MENU_ITEM, MENU_Z } from "@/components/ui";
import { useAuth } from "@/contexts/AuthContext";
import { useAccountLinks } from "@/lib/useAccountLinks";
import { useIsMobile } from "@/lib/useIsMobile";

// Lazy: the composer carries a canvas editor nobody loads on a normal visit,
// and the app shell is the one bundle every route pays for.
const ScreenshotComposer = lazy(
  () => import("@/components/collaboration/ScreenshotComposer"),
);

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
        <Icon name="camera" className="w-5 h-5" />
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
function AccountMenu() {
  const { user, logout } = useAuth();
  const links = useAccountLinks();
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
        <Avatar name={user?.name ?? ""} url={user?.avatar_url} />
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
            {/* The entries are shared with the phone's More sheet, see
                `useAccountLinks`. "Administration" rather than "Settings":
                /settings redirects to the profile, so for everybody but an admin
                a second entry was a different word for the first door. */}
            {links.map((link) => (
              <Link key={link.label} to={link.to} className={MENU_ITEM} onClick={() => setOpen(false)}>
                {link.label}
              </Link>
            ))}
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

/** What the app shell adds to every page header (Session 23-B, D155).
 *
 *  They arrive in `PageHeader` as context nodes rather than imports, because it
 *  lives in the primitives and those stay free of the router, react-query and
 *  the auth context.
 *
 *  A phone gets the two you need on every screen. The camera and the account are
 *  one tap away in the bar at the bottom (`PhoneNav`): four icons beside the
 *  title left it 114px, and the camera is not something one presses daily. */
export default function HeaderUtilities() {
  const isMobile = useIsMobile();
  if (isMobile) {
    return (
      <>
        <GlobalSearch />
        <NotificationBell />
      </>
    );
  }
  return (
    <>
      <GlobalSearch />
      <ReportButton />
      <NotificationBell />
      <AccountMenu />
    </>
  );
}
