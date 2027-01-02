import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { NavLink, Outlet, Link, useLocation, useNavigate } from "react-router-dom";
import ErrorBoundary from "@/components/ErrorBoundary";
import HeaderUtilities from "@/components/HeaderUtilities";
import Icon from "@/components/Icon";
import PagePending from "@/components/PagePending";
import { preloadPages } from "@/lib/pages";
import PhoneNav from "@/components/PhoneNav";
import { ICON_BUTTON, PageHeaderSlotsProvider, cx } from "@/components/ui";
import { MODULE_ICONS } from "@/components/NavIcons";
import { moduleOfRecord, useNav } from "@/lib/nav";
import { useIsMobile } from "@/lib/useIsMobile";
import { usePhoneBar } from "@/lib/usePhoneBar";
import { useStepBack } from "@/lib/useStepBack";
import { useTenantTheme } from "@/lib/useTenantTheme";
import { useAppliedTheme } from "@/lib/useAppearance";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import { useUnread } from "@/lib/useUnread";
import InstanceArmingBanner from "@/components/InstanceArmingBanner";

/** The number behind a menu entry. Folded there is no room for one beside the
 *  icon, so it becomes a dot pinned to the icon's corner and the count stays
 *  available as the tooltip. */
function UnreadBadge({ count, collapsed }: { count: number; collapsed: boolean }) {
  if (!count) return null;
  if (collapsed) {
    return (
      <span
        title={`${count} unread`}
        className="absolute top-1 right-1 w-2 h-2 rounded-full bg-accent-500 border border-bg"
      />
    );
  }
  return (
    <span className="ml-auto text-xs font-semibold bg-accent-fill text-accent-fg rounded-full px-1.5 py-0.5 leading-none">
      {count}
    </span>
  );
}

// Active state carries the ACTIVE COMPANY's accent (blue for tenant A, orange for
// tenant B) plus a left bar, so "which company am I in" and "where am I" are the
// same glance. Inactive entries stay neutral — accent is the scarce signal.
/** A tablet held upright has this menu too, and a finger on it. Asks for the finger and
 *  not for a width: under a mouse the entries stay as close as they are. */
const FINGER_HEIGHT = "[@media(pointer:coarse)]:min-h-[44px]";

const navLinkClass = (collapsed: boolean) => ({ isActive }: { isActive: boolean }) =>
  `relative flex items-center gap-2.5 py-2 rounded-lg text-sm transition-colors ${FINGER_HEIGHT} ${
    collapsed ? "justify-center px-2" : "pl-3.5 pr-3"
  } ${
    isActive
      ? "bg-accent-50 text-accent-700 font-medium before:absolute before:left-0 before:top-1.5 before:bottom-1.5 before:w-0.5 before:rounded-full before:bg-accent-500"
      : "text-gray-500 hover:bg-gray-100 hover:text-gray-800"
  }`;

// Collapsed state is a per-browser preference, not per-user data: it belongs to
// how someone works at this screen, so it never travels to the server.
const COLLAPSE_KEY = "bf2.sidebar.collapsed";

// The tenant switcher moved OUT of the sidebar (decision 2026-07-13,
// Optimierungsrunde Finance/Invoicing): tenant-scoped modules carry their own
// selector (Finance has one incl. "Both companies"); aggregating views don't
// show one at all. The global default company lives in Settings → Profile.

export default function Layout() {
  // No `useAuth()` here since FB6: the avatar and the log-out button were the
  // only readers, and both live in the account menu now. The sidebar renders
  // navigation and the brand, nothing about the person.
  const location = useLocation();
  const theme = useAppliedTheme();
  const { items: visibleNav } = useNav();
  const unread = useUnread(visibleNav.map((item) => item.to));

  // A phone has no sidebar and no drawer: its menu is the bar at the bottom
  // (`PhoneNav`, 2026-12-30). A desktop always has the sidebar, also when the
  // text is so large that the list has to scroll: it was briefly off-canvas
  // there too, and the operator’s verdict was the right one, a sidebar that disappears
  // when you change a preference reads as a broken screen (2026-08-02).
  const isMobile = useIsMobile();

  // Collapsible sidebar (the operator 2026-07-26): folded away it leaves the icons
  // only, which buys back 11rem of content width. Read from localStorage during
  // the first render rather than in an effect, so the sidebar does not visibly
  // jump from wide to narrow on every page load.
  const [folded, setFolded] = useState(() => localStorage.getItem(COLLAPSE_KEY) === "1");
  function toggleFolded() {
    setFolded((v) => {
      localStorage.setItem(COLLAPSE_KEY, v ? "0" : "1");
      return !v;
    });
  }

  // What the shell contributes to every page header since D155. Memoised
  // because the context value is built from these: an inline element would be a
  // new node on every Layout render and would re-render the open screen's
  // header along with it.
  //
  // The wordmark sat under the logo until the operator moved it ("der text bright
  // future os wandert in den header links, rechts vom logo", 2026-08-02). It
  // stands there only where there is room for it AND the page's own buttons;
  // below that the title starts at the same place on every screen, without it.
  const wordmark = useMemo(
    () => (
      <Link
        to="/"
        className="hidden xl:flex h-14 w-44 flex-shrink-0 items-center text-xs font-medium tracking-wide text-gray-500 hover:text-gray-800 transition-colors whitespace-nowrap"
      >
        OpenBackoffice
      </Link>
    ),
    [],
  );
  const utilities = useMemo(() => <HeaderUtilities />, []);

  // A record on a phone shows the way back to its list. Back means back: to the
  // list with its filters as they were, or to wherever one came from. Only
  // somebody who landed here directly, from a link in a mail, is sent to the
  // module.
  const navigate = useNavigate();
  const stepBack = useStepBack();
  const parent = isMobile ? moduleOfRecord(location.pathname) : null;
  const back = useMemo(
    () =>
      parent ? (
        <button
          type="button"
          onClick={() => stepBack(() => navigate(parent.to))}
          aria-label={`Back, ${parent.label}`}
          className={cx(ICON_BUTTON, "-ml-3 my-1.5")}
        >
          <Icon name="back" className="w-6 h-6" />
        </button>
      ) : undefined,
    [parent, stepBack, navigate],
  );

  // The bell now lives ONLY in `PageHeader`, so a route that renders none is a
  // route with no way to reach notifications or help. React cannot express
  // "this subtree must contain X", so development says it out loud rather than
  // production failing quietly. Six routes were in exactly this state when the
  // consolidation started — all of them hand-rolled an <h1> instead.
  const headerSeenOn = useRef<string | null>(null);
  const registerPageHeader = useCallback(() => {
    headerSeenOn.current = window.location.pathname;
    return () => {};
  }, []);
  // The screen that was asked for comes first, the others while nobody waits.
  useEffect(() => {
    const timer = setTimeout(() => void preloadPages(), 2000);
    return () => clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (!import.meta.env.DEV) return;
    const path = location.pathname;
    // TWO checks, because the 23-A version asked only the slow question and
    // therefore could not see the fault it was written for.
    //
    // At 4000ms it caught "this route never renders a header" — a permanent
    // hole. But a loading state that skips the header and resolves in 300ms
    // passed silently, and that is the common case: the bell blinks out on
    // every single navigation and the guard called it clean. So the FIRST
    // PAINT is now its own question. Both were needed to find the seven detail
    // pages this session repaired; the slow one alone found none of them.
    const early = setTimeout(() => {
      if (headerSeenOn.current !== path) {
        console.warn(
          `[layout] ${path} painted without a <PageHeader> before showing one: ` +
            `the bell and the help link blink out on every navigation here. ` +
            `Use <PageState> for the loading and error branches.`,
        );
      }
    }, 120);
    const never = setTimeout(() => {
      if (headerSeenOn.current !== path) {
        console.error(
          `[layout] ${path} rendered no <PageHeader>: no notification bell, no help link on this screen.`,
        );
      }
    }, 4000);
    return () => {
      clearTimeout(early);
      clearTimeout(never);
    };
  }, [location.pathname]);

  // How wide the content area actually is, published for `PageHeader`
  // (2026-08-07). the operator: *"bei new employee, new invoice … rutscht der
  // header-profil bereich nach links … dann hört der trennstrich unter dem
  // header einfach vor dem rechten bildschirmrand auf."*
  //
  // The cause is not the header and not the form: eleven screens wrap their
  // whole page — header included — in a `max-w-4xl` reading-width box, so the
  // one bar that is supposed to belong to the APP inherited the width of the
  // PAGE. It ended early, the divider stopped mid-screen, and the bell moved
  // between routes. `PageState` did it too, which is why the bar jumped once
  // more while a screen was still loading.
  //
  // Fixing the eleven wrappers would fix today and not tomorrow — the twelfth
  // screen reintroduces it, exactly as `PageState` did. So the bar takes its
  // width from <main> instead of from whatever box it happens to sit in. One
  // number, measured rather than assumed, so it survives the sidebar folding,
  // the drawer, and a window resize.
  //
  // WHAT THE SCROLLBAR HAS TO DO WITH IT — do not observe <main> itself again
  // (2026-12-11). the operator measured a 1024px screen where `--main-w` stood at
  // 744 while `main.clientWidth` was 729: exactly one scrollbar too wide, and
  // `main` really did scroll sideways (`scrollLeft = 50` landed at 15, so not
  // the negative-margin trap the screen audit warns about). It reproduced on
  // /staff and on /finance?tab=expenses but not on /finance?tab=outgoing —
  // the routes that paint a short skeleton first and grow a scrollbar only
  // when the data lands.
  //
  // Observing <main> made this publisher feed itself, which is visible frame
  // by frame in the trace of that load:
  //
  //     cw 744  mw 744  ch 707     content still short, no scrollbar
  //     cw 729  mw 744  ch 692  ←  rows arrive: vertical scrollbar takes 15px
  //                                of width, and the bar — still 744 wide and
  //                                sitting INSIDE main — now overflows it, so
  //                                main grows a HORIZONTAL scrollbar and loses
  //                                15px of height as well
  //     cw 729  mw 729  ch 707     the next notification corrects it
  //
  // A `ResizeObserver` watches the content box in BOTH axes, so that stolen
  // height re-notified the very observer whose callback had caused it. The
  // frame logs `ResizeObserver loop completed with undelivered notifications`
  // at precisely that moment, and that error is not cosmetic: the skipped
  // record is the CORRECTIVE one. It is normally re-delivered a frame later,
  // which is why this looked fine most of the time — but nothing re-delivers
  // it if no further resize follows, and then the stale 744 stands for good.
  // Measured head-on: with the loop deliberately saturated, a 15px change in
  // `main.clientWidth` was never published at all.
  //
  // So the width is read off a zero-height probe that is a CHILD of <main>
  // instead. Its width is main's content width, so it changes for every reason
  // the published number has to change — the vertical scrollbar coming and
  // going, the sidebar folding, the drawer, a window resize — but it cannot be
  // changed by the bar's own width, because a wide child overflows <main>
  // without widening it. The callback can no longer trigger itself, the loop
  // stays one level deep, and there is nothing left to drop. `publish()` still
  // reports `main.clientWidth`, which is what the bar needs: the probe sits
  // inside main's padding, the bar spans it.
  const mainRef = useRef<HTMLElement | null>(null);
  const widthProbeRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el = mainRef.current;
    const probe = widthProbeRef.current;
    if (!el || !probe) return;
    const publish = () =>
      document.documentElement.style.setProperty("--main-w", `${el.clientWidth}px`);
    publish();
    const observer = new ResizeObserver(publish);
    observer.observe(probe);
    // Belt and braces for the one thing the probe cannot see on its own: a
    // viewport change that leaves main's content width untouched (zoom, a
    // scrollbar appearing on the document rather than on main).
    window.addEventListener("resize", publish);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", publish);
      document.documentElement.style.removeProperty("--main-w");
    };
  }, []);

  usePhoneBar(mainRef, isMobile);

  // Repaints every accent surface in the active company's colour.
  useTenantTheme();
  const branding = useInstanceBranding();

  return (
    // h-screen (not min-h-screen): the page must never grow with long content,
    // only <main> scrolls — otherwise the sidebar footer (user chip / logout)
    // slides below the fold on long pages like the Finance card grid.
    //
    // `h-dvh`, not `h-screen` (MOB-MAIL): on a phone 100vh is the height WITHOUT
    // the browser's own bars, so while they show, the bottom of every screen sat
    // underneath them, and with it whatever a page keeps there.
    <div className="h-dvh flex bg-surface">
      {/* Sidebar. Darker than the page it frames (--bg vs --surface), which is
          what separates it — no border needed to do the work. */}
      {!isMobile && (
      <aside
        className={`${
          folded ? "w-16" : "w-56"
        } transition-[width] bg-bg border-r border-border flex flex-col flex-shrink-0 print:hidden`}
      >
        {/* Brand block: the INSTALLATION's logo (NI-2, Settings → Instance),
            per theme, or its name as text while it has none.

            ONE height, the same as the page header's bar next to it (3.5rem plus
            the rule), and that is what makes the two rules read as one line and
            puts the logo on the same centre line as the title (the operator,
            2026-08-02). It used to consume the header's MEASURED height, so
            every page whose header needed a second row pushed the whole menu
            down: the first entry sat at 86px on Mail and at 191 on POS
            (2026-12-30). Now the header's bar is constant too, and everything
            that made it taller stands below the rule. */}
        <div className="flex h-[calc(3.5rem+1px)] flex-shrink-0 items-center justify-center border-b border-border overflow-hidden">
          <Link
            to="/"
            aria-label={`${branding.label}, go to dashboard`}
            className="flex items-center justify-center h-full w-full hover:bg-gray-100 transition-colors"
          >
            {/* `useAppliedTheme()` rather than `user?.theme` (23-X): one source
                for the mark, shared with the login screen, and correct during
                the window before /auth/me answers instead of flashing the dark
                mark at a light-theme user. */}
            {branding.logoFor(theme) ? (
              <img
                src={branding.logoFor(theme) ?? undefined}
                alt={branding.label}
                className={cx(folded ? "h-10" : "h-full max-h-14", "w-auto max-w-full object-contain")}
              />
            ) : branding.loaded ? (
              // No logo yet: the name, in the neutral chrome colour. Folded,
              // only its first letter fits the 64px rail.
              <span className="px-3 text-sm font-semibold text-gray-900 truncate">
                {folded ? branding.label.slice(0, 1) : branding.label}
              </span>
            ) : null}
          </Link>
        </div>

        {/* `min-h-0` is load-bearing, not tidiness: a flex child defaults to
            `min-height: auto`, so `flex-1 overflow-y-auto` alone refuses to
            shrink below its content and the list grows straight THROUGH the
            collapse button and the avatar below it. Latent since the sidebar
            was built and exposed by the ninth entry (Knowledge, Session 19) at
            125% text scale: the audit caught "Settings" occluded by the
            collapse button. */}
        <nav
          className={cx("flex-1 min-h-0 overflow-y-auto space-y-0.5", folded ? "p-2" : "p-3")}
        >
          {/* "My page" used to be hardcoded right here, above the loop, which
              is what made it the one entry nobody could sort or hide. It is a
              registry entry since FB6 — gated by the employee link rather than
              by a module — so it goes through the same loop as the rest. */}
          {visibleNav.map((item) => {
            const ModuleIcon = MODULE_ICONS[item.icon];
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={navLinkClass(folded)}
                title={folded ? item.label : undefined}
                aria-label={folded ? item.label : undefined}
              >
                <ModuleIcon className={folded ? "w-5 h-5" : undefined} />
                {!folded && <span>{item.label}</span>}
                <UnreadBadge count={unread[item.to] ?? 0} collapsed={folded} />
              </NavLink>
            );
          })}
        </nav>

        {/* `flex-shrink-0` is the repair for the Session 20 finding ("at 1280x720
            the collapse button covers Settings"): in a flex column a sibling with
            a default `flex-shrink: 1` gives up its own height before the scroll
            area does, so the two ended up on the same pixels. */}
        <button
          onClick={toggleFolded}
          title={folded ? "Expand sidebar" : "Collapse sidebar"}
          aria-label={folded ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!folded}
          className={`flex flex-shrink-0 mx-2 mb-1 items-center gap-2 rounded-lg py-2 text-xs text-gray-400 hover:bg-gray-100 hover:text-gray-800 transition-colors ${FINGER_HEIGHT} ${
            folded ? "justify-center px-2" : "px-3"
          }`}
        >
          <Icon name={folded ? "sidebarOpen" : "sidebarFold"} />
          {!folded && "Collapse"}
        </button>
      </aside>
      )}

      {/* Content column. min-w-0 lets wide children (tables, card grids) shrink
          rather than pushing the flex row past the viewport — without it a full
          width page can force the whole layout to scroll sideways. */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* SAFE-1b: outside <main>, so it neither scrolls away nor sits under
            the sticky page header. Renders nothing while every configured
            channel is armed. */}
        <InstanceArmingBanner />
        <main
          ref={mainRef}
          // On a phone the bottom padding comes from index.css: it keeps the end of
          // every page clear of the bar and of the page's floating action.
          className="flex-1 min-w-0 overflow-auto p-4 md:p-6"
        >
          {/* The width probe for `--main-w`. Zero height, so it adds nothing to
              the page; full content width, so it reports what the app bar has
              to span. It is observed INSTEAD of <main> on purpose — the long
              note above the observer says what happens when <main> is watched
              directly, and it is not a theory. */}
          <div ref={widthProbeRef} aria-hidden className="h-0" />
          {/* Keyed by path so navigation clears a caught error automatically */}
          <ErrorBoundary key={location.pathname}>
            <PageHeaderSlotsProvider
              leading={wordmark}
              utilities={utilities}
              back={back}
              onMount={registerPageHeader}
            >
              <Suspense fallback={<PagePending />}>
                <Outlet />
              </Suspense>
            </PageHeaderSlotsProvider>
          </ErrorBoundary>
        </main>
      </div>
      {isMobile && <PhoneNav main={mainRef} />}
    </div>
  );
}
