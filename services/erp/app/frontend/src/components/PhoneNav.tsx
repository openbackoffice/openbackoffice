import { lazy, Suspense, useState, type RefObject } from "react";
import { Link, useLocation } from "react-router-dom";
import Icon from "@/components/Icon";
import Avatar from "@/components/Avatar";
import { MODULE_ICONS } from "@/components/NavIcons";
import { SHEET_ROW, Sheet, cx } from "@/components/ui";
import { useAuth } from "@/contexts/AuthContext";
import { isUnder, useNav, type NavItem } from "@/lib/nav";
import { useAccountLinks } from "@/lib/useAccountLinks";
import { useUnread } from "@/lib/useUnread";

const ScreenshotComposer = lazy(() => import("@/components/collaboration/ScreenshotComposer"));

/** How many modules stand in the bar itself. The fifth place is More. */
const IN_BAR = 4;

/** The menu of a phone (2026-12-30): the first four modules one tap away at the
 *  bottom, and behind More the whole menu with everything about the account.
 *
 *  ⚠️ The whole one, with the four from the bar. The open sheet covers the bar, so
 *  whoever opened it and then wanted Mail had to close it first (the operator, on the
 *  day it went live).
 *
 *  It replaces three things that all did part of this job: the burger in the
 *  header, the drawer it opened, and the floating button that stood in for the
 *  burger once the header had scrolled away. Changing the module took two taps
 *  and the first of them was at the top of the screen, out of reach of the thumb
 *  that holds the phone. the operator: "umständlich, viele clicks. bulky buttons und
 *  unused real estate."
 *
 *  Which four is the person's own order of the menu (Edit layout), the same one
 *  the sidebar follows. It leaves while you read down a page and returns when
 *  you turn around (`usePhoneBar`). A tap on the module you are already in goes
 *  to the top of it, as on every phone. */
export default function PhoneNav({ main }: { main: RefObject<HTMLElement> }) {
  const { pathname } = useLocation();
  const { user, can, logout } = useAuth();
  const { items } = useNav();
  const account = useAccountLinks();
  const unread = useUnread(items.map((i) => i.to));
  const [more, setMore] = useState(false);
  const [reporting, setReporting] = useState(false);

  const bar = items.slice(0, IN_BAR);
  const rest = items.slice(IN_BAR);
  const elsewhere = !bar.some((item) => isUnder(pathname, item));
  const waiting = rest.some((item) => unread[item.to]);

  return (
    <>
      <nav
        data-phone-nav
        aria-label="Modules"
        className="fixed inset-x-0 bottom-0 z-20 border-t border-border bg-surface/95 pb-[env(safe-area-inset-bottom)] pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)] backdrop-blur print:hidden"
      >
        <div className="flex h-[52px] px-1">
          {bar.map((item) => (
            <BarLink
              key={item.to}
              item={item}
              active={isUnder(pathname, item)}
              count={unread[item.to] ?? 0}
              onAgain={() => main.current?.scrollTo({ top: 0, behavior: "smooth" })}
            />
          ))}
          <button
            type="button"
            onClick={() => setMore(true)}
            aria-haspopup="dialog"
            aria-expanded={more}
            className={cx(SLOT, elsewhere ? "text-accent-700" : "text-gray-500")}
          >
            <span className="relative">
              <Icon name="more" className="h-5 w-5" />
              {waiting && <span className="absolute -right-1 top-0 h-2 w-2 rounded-full bg-accent-fill" />}
            </span>
            <span className="text-xs">More</span>
          </button>
        </div>
      </nav>

      {more && (
        <Sheet title="More" onClose={() => setMore(false)} flush>
          {items.length > 0 && (
            <div className="grid grid-cols-2 border-b border-border pb-2">
              {items.map((item) => {
                const ModuleIcon = MODULE_ICONS[item.icon];
                const active = isUnder(pathname, item);
                return (
                  <Link
                    key={item.to}
                    to={item.to}
                    onClick={() => setMore(false)}
                    aria-current={active ? "page" : undefined}
                    className={cx(SHEET_ROW, "pr-1.5", active && "font-medium text-accent-700")}
                  >
                    <ModuleIcon className={cx("h-5 w-5", !active && "text-gray-500")} />
                    <span className="min-w-0 truncate">{item.label}</span>
                    {(unread[item.to] ?? 0) > 0 && <Count value={unread[item.to]} className="ml-auto" />}
                  </Link>
                );
              })}
            </div>
          )}
          <div className="pt-2">
            {account.map((link) => (
              <Link key={link.label} to={link.to} onClick={() => setMore(false)} className={SHEET_ROW}>
                {link.icon === "user" && user ? (
                  <Avatar name={user.name} url={user.avatar_url} className="-ml-1 h-7 w-7 text-xs" />
                ) : (
                  <Icon name={link.icon} className="h-5 w-5 text-gray-500" />
                )}
                <span className="min-w-0 truncate">{link.icon === "user" && user ? user.name : link.label}</span>
              </Link>
            ))}
            {can("collaboration", "manage") && (
              <button
                type="button"
                className={SHEET_ROW}
                onClick={() => {
                  setMore(false);
                  setReporting(true);
                }}
              >
                <Icon name="camera" className="h-5 w-5 text-gray-500" />
                Report a bug or an idea
              </button>
            )}
            <button type="button" className={SHEET_ROW} onClick={() => logout()}>
              <Icon name="logout" className="h-5 w-5 text-gray-500" />
              Log out
            </button>
          </div>
        </Sheet>
      )}
      {reporting && (
        <Suspense fallback={null}>
          <ScreenshotComposer onClose={() => setReporting(false)} />
        </Suspense>
      )}
    </>
  );
}

/** One place in the bar. The text is 12px because that is the smallest size this
 *  app uses, not 10 as phones like to do it. */
const SLOT =
  "relative flex min-w-0 flex-1 flex-col items-center justify-center gap-0.5 font-medium transition-colors " +
  "focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent-500";

function BarLink({
  item,
  active,
  count,
  onAgain,
}: {
  item: NavItem;
  active: boolean;
  count: number;
  onAgain: () => void;
}) {
  const { pathname } = useLocation();
  const ModuleIcon = MODULE_ICONS[item.icon];
  return (
    <Link
      to={item.to}
      aria-current={active ? "page" : undefined}
      onClick={(e) => {
        if (pathname !== item.to) return;
        e.preventDefault();
        onAgain();
      }}
      className={cx(SLOT, active ? "text-accent-700" : "text-gray-500")}
    >
      <span className="relative">
        <ModuleIcon className="h-5 w-5" />
        {count > 0 && <Count value={count} className="absolute -right-3 -top-1.5" />}
      </span>
      <span className="max-w-full truncate text-xs tracking-tight">{item.label}</span>
    </Link>
  );
}

function Count({ value, className }: { value: number; className?: string }) {
  return (
    <span
      className={cx(
        "h-4 min-w-4 rounded-full bg-accent-fill px-1 text-center text-xs font-semibold leading-4 text-accent-fg",
        className,
      )}
    >
      {value > 99 ? "99+" : value}
      <span className="sr-only"> unread</span>
    </span>
  );
}
