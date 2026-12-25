import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { NavLink, Outlet, Link, useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Channel, InboxResponse } from "@/lib/types";
import ErrorBoundary from "@/components/ErrorBoundary";
import HeaderUtilities, { NavBurger } from "@/components/HeaderUtilities";
import { PageHeaderSlotsProvider, TOUCH_TARGET } from "@/components/ui";
import { MODULE_ICONS } from "@/components/NavIcons";
import { useNav } from "@/lib/nav";
import { useIsMobile } from "@/lib/useIsMobile";
import { useTenantTheme } from "@/lib/useTenantTheme";
import { useAppliedTheme } from "@/lib/useAppearance";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import InstanceArmingBanner from "@/components/InstanceArmingBanner";


/** Unread count for the nav badge — the inbox response carries it (S7 note).
 *  Companies without a mailbox (tenant A until phase 2) just report zero. */
function MailBadge({ collapsed }: { collapsed: boolean }) {
  const { data } = useQuery<InboxResponse>({
    queryKey: ["mail-unread-badge"],
    queryFn: () => api.get("/mail/inbox", { params: { limit: 1 } }).then((r) => r.data),
    refetchInterval: 60_000,
    staleTime: 55_000,
  });
  if (!data || data.unread === 0) return null;
  // Folded there is no room for a number beside the icon, so it becomes a dot
  // pinned to the icon's corner. The count stays available as the tooltip.
  if (collapsed) {
    return (
      <span
        title={`${data.unread} unread`}
        className="absolute top-1 right-1 w-2 h-2 rounded-full bg-accent-500 border border-bg"
      />
    );
  }
  return (
    <span className="ml-auto text-xs font-semibold bg-accent-fill text-accent-fg rounded-full px-1.5 py-0.5 leading-none">
      {data.unread}
    </span>
  );
}

/** Unread posts across every channel this user can read (Session 22-B).
 *
 *  Deliberately the same list the Collaboration screen loads, under the same
 *  query key: React Query then serves both from one request, and opening the
 *  screen does not fire a second one. `unread_count` is computed per channel by
 *  the backend and already excludes the reader's own posts. */
function CollaborationBadge({ collapsed }: { collapsed: boolean }) {
  const { data } = useQuery<Channel[]>({
    queryKey: ["channels", false],
    queryFn: () => api.get("/channels").then((r) => r.data),
    refetchInterval: 60_000,
    staleTime: 20_000,
  });
  // Muted channels still count here. Mute means "do not put this in front of
  // me", and a total on a nav entry is the mildest possible surface; hiding it
  // entirely would make a muted channel unreadable-by-accident.
  const unread = (data ?? []).reduce((sum, channel) => sum + channel.unread_count, 0);
  if (unread === 0) return null;
  if (collapsed) {
    return (
      <span
        title={`${unread} unread`}
        className="absolute top-1 right-1 w-2 h-2 rounded-full bg-accent-500 border border-bg"
      />
    );
  }
  return (
    <span className="ml-auto text-xs font-semibold bg-accent-fill text-accent-fg rounded-full px-1.5 py-0.5 leading-none">
      {unread}
    </span>
  );
}

// Active state carries the ACTIVE COMPANY's accent (blue for tenant A, orange for
// tenant B) plus a left bar, so "which company am I in" and "where am I" are the
// same glance. Inactive entries stay neutral — accent is the scarce signal.
// `TOUCH_TARGET` on the entries themselves (23-D): below md this list IS the
// drawer, so it is the app's primary navigation on a phone — and it was the one
// place 23-B's 44px floor never reached, because the floor lives in `Button` and
// the field base and these are `NavLink`s. Measured at 36px with 4px neighbours,
// which is the audit's `tight` bucket exactly.
const navLinkClass = (collapsed: boolean) => ({ isActive }: { isActive: boolean }) =>
  `relative flex items-center gap-2.5 py-2 rounded-lg text-sm transition-colors ${TOUCH_TARGET} ${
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

  // Collapsible sidebar (the operator 2026-07-26): folded away it leaves the icons
  // only, shrinks the logo and drops the wordmark, which buys back 11rem of
  // content width. Read from localStorage during the first render rather than
  // in an effect, so the sidebar does not visibly jump from wide to narrow on
  // every page load.
  //
  // It applies from md up only. Below that the sidebar is a drawer, where
  // "folded" would mean a strip of icons over the content — the worst of both.
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem(COLLAPSE_KEY) === "1",
  );
  function toggleCollapsed() {
    setCollapsed((v) => {
      localStorage.setItem(COLLAPSE_KEY, v ? "0" : "1");
      return !v;
    });
  }

  // Mobile drawer (Session 23-A). Not persisted: an open drawer is a moment,
  // not a preference, and restoring one on load would cover the page somebody
  // just navigated to.
  const [navOpen, setNavOpen] = useState(false);
  const isMobile = useIsMobile();

  /* The sidebar is off-canvas below md and nowhere else.
   *
   * It was briefly wider than that. the operator asked on 2026-08-02 for the menu to
   * become a burger "before you have to scroll it", which was built and
   * measured — and then he hit the consequence within minutes: raising the text
   * size on a laptop made eleven entries stop fitting, so the sidebar vanished
   * mid-setting and read as a broken screen. His verdict, and it is the right
   * one: a menu that scrolls is fine, a sidebar that disappears when you change
   * a preference is not.
   *
   * What was actually wrong is narrower than "it scrolls", and it is the thing
   * known-context.md has carried as unfixed since Session 20: at 1280x720 the
   * collapse button COVERED the bottom entry. Scrolling was never the fault —
   * the footer overlapping the list was. That is fixed where it belongs, in the
   * markup below (`shrink-0` on both footer blocks so the scroll area yields to
   * them instead of running underneath), rather than by removing the sidebar. */
  const drawer = isMobile;

  // In drawer mode it IS a modal: a scrim makes everything behind it inert, so
  // it gets the role that says so. Docked, the same element is a permanent
  // landmark and must not claim to be a dialog.
  const asDialog = drawer && navOpen;
  // Leaving `navOpen` true after the sidebar re-docks would strand the scrim's
  // state and the aside's open transform.
  useEffect(() => {
    if (!drawer) setNavOpen(false);
  }, [drawer]);
  // Close it on navigation — on a phone the drawer covers the screen, so
  // leaving it open after a tap would hide the page it just opened.
  useEffect(() => {
    setNavOpen(false);
  }, [location.pathname]);
  useEffect(() => {
    if (!navOpen) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setNavOpen(false);
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [navOpen]);

  // What the shell contributes to every page header since D155. Memoised
  // because the context value is built from these: an inline element would be a
  // new node on every Layout render and would re-render the open screen's
  // header along with it.
  // The burger, plus the wordmark that used to sit under the logo (the operator
  // 2026-08-02: "der text OpenBackoffice wandert in den header links, rechts
  // vom logo"). It reads as a wordmark rather than a heading — small, muted,
  // and separated from the page title by a rule, the same device D155 uses on
  // the other side to say "this belongs to the app, not to the screen".
  //
  // Hidden below md, where the burger owns that spot and 375px has no room for
  // both; the drawer carries the brand there instead.
  const burger = useMemo(
    () => (
      <>
        <NavBurger show={drawer} onOpen={() => setNavOpen(true)} />
        {/* The matching rule on this side is gone too — see the note in
            `PageHeader` next to the other one. */}
        <span className="hidden md:flex items-center self-center order-1">
          <Link
            to="/"
            className="text-xs font-medium tracking-wide text-gray-500 hover:text-gray-800 transition-colors whitespace-nowrap"
          >
            OpenBackoffice
          </Link>
        </span>
      </>
    ),
    // `drawer` belongs here: without it the memo would freeze the burger's
    // first answer and the button would never appear when the menu stops
    // fitting. Memoising on a value that changes is a bug, not an optimisation.
    [drawer],
  );
  const utilities = useMemo(() => <HeaderUtilities />, []);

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

  /* The floating menu button appears only once the header burger has scrolled
     away (FB10 Teil 2b).
     Two problems, one answer. The purpose of the button is the moment the
     burger is gone — halfway down a long list on a phone — so at the top of the
     page it is pure redundancy. And a fixed button covers whatever sits at the
     bottom left: the screen audit caught it lying across the theme switcher on
     the profile page, in the initial view, before any scrolling. Showing it
     only when it is needed removes both.
     The threshold is roughly the header's own height: below that the burger is
     still on screen. */
  const [scrolledPast, setScrolledPast] = useState(false);
  useEffect(() => {
    const el = mainRef.current;
    if (!el || !drawer) {
      setScrolledPast(false);
      return;
    }
    const onScroll = () => setScrolledPast(el.scrollTop > 80);
    onScroll();
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, [drawer]);

  // Repaints every accent surface in the active company's colour.
  useTenantTheme();
  const branding = useInstanceBranding();

  // Folded only counts from md up: the drawer always shows full labels.
  const folded = collapsed;

  return (
    // h-screen (not min-h-screen): the page must never grow with long content,
    // only <main> scrolls — otherwise the sidebar footer (user chip / logout)
    // slides below the fold on long pages like the Finance card grid.
    <div className="h-screen flex bg-surface">
      {/* Scrim, full-viewport on purpose so a tap anywhere outside the drawer
          closes it. The screen audit treats a cover this size as a deliberate
          scrim rather than an occlusion (trap 5).
          Gated on `drawer` in JS rather than on `md:hidden` in CSS since
          2026-08-02: the sidebar now un-docks for a reason CSS cannot see (the
          menu not fitting), and a scrim that disagreed with the sidebar about
          which mode it is in would either block a docked page or leave a drawer
          with no way out. */}
      {navOpen && drawer && (
        <div
          className="fixed inset-0 z-30 bg-gray-950/60"
          onClick={() => setNavOpen(false)}
          aria-hidden="true"
        />
      )}

      {/* Sidebar. Darker than the page it frames (--bg vs --surface), which is
          what separates it — no border needed to do the work.
          Docked it is an ordinary flex column; as a drawer it is fixed and
          slides in. Which one is `drawer` above: below md always, and above md
          whenever the menu would have to scroll. */}
      <aside
        role={asDialog ? "dialog" : undefined}
        aria-modal={asDialog ? true : undefined}
        aria-label={asDialog ? "Menu" : undefined}
        className={`${
          drawer
            ? `w-64 fixed inset-y-0 left-0 transition-transform duration-200 ${
                navOpen ? "translate-x-0" : "-translate-x-full"
              }`
            : `${folded ? "w-16" : "w-56"} static translate-x-0 transition-[width]`
        } bg-bg border-r border-border flex flex-col flex-shrink-0 z-40`}
      >
        {/* Brand block: the INSTALLATION's logo (NI-2, Settings → Instance),
            per theme, or its name as text while it has none. Until NI-2 this
            was a company mark compiled into the bundle. The logo leads at
            ~2.5x its old size (the operator 2026-07-25). */}
        {/* the operator, 2026-08-02, from a laptop screenshot — three changes in one
            block, and they are one change really: this bar was 166px tall while
            the page header beside it ended at 115px, so the two rules that are
            supposed to read as ONE line across the screen were 51px apart.
              · the wordmark moved OUT of here and into the header (see there),
              · the padding around the logo is minimal now ("fast kein rahmen"),
              · and the height is no longer whatever the contents add up to — it
                is `--page-header-h`, the number the page header already
                measures and publishes for the sticky toolbar (23-B).
            Consuming that variable rather than matching a constant is what
            makes the lines meet at EVERY text scale (100–150%) and with a title
            that wraps to two lines. A hardcoded height would have been correct
            only at the size I happened to test. The fallback keeps the block
            sane on a route whose header has not measured itself yet. */}
        <div
          className={`flex items-center justify-center border-b border-border overflow-hidden ${drawer ? "h-[4.5rem] py-2" : ""}`}
          // Height AND top padding, because matching the header's height alone
          // was not enough and the measurement said so: the rules still sat
          // 30px apart. `PageHeader` is sticky INSIDE <main>, so it starts below
          // main's own `sm:p-6` padding — 1.5rem, which is exactly 30px at the
          // shipped 125% scale. The sidebar starts at 0. So the block spans the
          // padding as well, and repeats it as padding of its own so the LOGO
          // ends up on the same centre line as the wordmark and the title
          // rather than 30px above them.
          // Plain spaces around the `-`/`+` here: this is a real style
          // attribute, not a Tailwind arbitrary value — the underscore rule
          // that bit the notification panel applies only to class names.
          // Exactly the header's height, no longer "+ main's padding".
          // The padding used to be part of this sum because the header sat
          // INSIDE <main> and started 24px down. Since it was pulled out of that
          // padding (2026-08-02, so it can scroll away and so its contents line
          // up with the logo), both boxes start at 0 and end at the same y —
          // which is what makes the two rules meet AND the logo share a centre
          // line with the title. One number, two alignments.
          //
          // Docked only (2026-11-15). As a DRAWER the sidebar lies over the
          // page, so there is no rule beside it to meet, and borrowing the
          // header's height just pushed the menu down: 209px of brand block on
          // a contact page at 375px, with the 56px logo floating in it. There
          // the block is the logo plus `py-2`.
          style={drawer ? undefined : { height: "var(--page-header-h, 3.5rem)" }}
        >
          <Link
            to="/"
            aria-label={`${branding.label}, go to dashboard`}
            className="flex items-center justify-center h-full w-full hover:bg-gray-100 transition-colors"
          >
            {/* (History; capped since 2026-11-15, see the next comment.)
                `h-full`, so it is as large as the box allows at any text scale —
                no fixed number to go stale, which matters because the box takes
                its height from `--page-header-h` (the operator 2026-08-02: fill the
                upper left corner). 47% of the block before, then 79%, now the
                full height.
                ⚠️ The side gaps that remain are NOT slack and cannot be tuned
                away: the logo is 1.75:1 and this box is 2.75:1, so filling the
                height exactly is the largest it can be. Filling the width too
                would mean stretching or cropping the mark, which is the one
                thing a brand asset must not do. */}
            {/* `useAppliedTheme()` rather than `user?.theme` (23-X): one source
                for the mark, shared with the login screen, and correct during
                the window before /auth/me answers instead of flashing the dark
                mark at a light-theme user. */}
            {/* ⚠️ `h-full` ALONE WAS THE BUG (the operator 2026-11-15, his phone and
                a colleague’s PC: "das logo ist viel zu gross"). This box takes the
                header's measured height, and the header grows whenever it wraps:
                a page whose actions need a second row, a title on two lines, a
                larger text size. The logo grew with it. Measured at 1280px:
                56px tall on the dashboard, 100px on a contact at 100% text,
                200px at 125%, 210px at 150%; on a phone it filled the drawer.
                `max-h-14` (3.5rem) caps it at ONE header row — `py-1.5` plus the
                44px controls — which is exactly what it was on every page whose
                header did not wrap, and the same `h-14` the login screen uses.
                In rem, so it follows the text size on a desktop (56/70/84px at
                100/125/150%) and stays 56px on a phone, where the scale is
                pinned to 1. The box keeps the header's height so the two rules
                still meet; the logo just sits centred in it. */}
            {branding.logoFor(theme) ? (
              <img
                src={branding.logoFor(theme) ?? undefined}
                alt={branding.label}
                className={`${folded ? "md:h-10 md:w-auto" : ""} h-full max-h-14 w-auto max-w-full object-contain`}
              />
            ) : branding.loaded ? (
              // No logo yet: the name, in the neutral chrome colour. Folded,
              // only its first letter fits the 64px rail — from md up, because
              // below md the sidebar is the drawer and always shows labels.
              <span className="px-3 text-sm font-semibold text-gray-900 truncate">
                {folded ? (
                  <>
                    <span className="md:hidden">{branding.label}</span>
                    <span className="hidden md:inline">{branding.label.slice(0, 1)}</span>
                  </>
                ) : (
                  branding.label
                )}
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
          className={`flex-1 min-h-0 overflow-y-auto ${folded ? "md:p-2 p-3" : "p-3"} space-y-0.5`}
        >
          {/* "My page" used to be hardcoded right here, above the loop, which
              is what made it the one entry nobody could sort or hide. It is a
              registry entry since FB6 — gated by the employee link rather than
              by a module — so it goes through the same loop as the rest. */}
          {visibleNav.map((item) => {
            const Icon = MODULE_ICONS[item.icon];
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={navLinkClass(folded)}
                title={folded ? item.label : undefined}
              >
                <Icon className={folded ? "w-5 h-5" : undefined} />
                <span className={folded ? "md:hidden" : ""}>{item.label}</span>
                {item.to === "/mail" && <MailBadge collapsed={folded} />}
                {item.to === "/collaboration" && <CollaborationBadge collapsed={folded} />}
              </NavLink>
            );
          })}
        </nav>

        {/* The collapse control sits at the bottom of the nav, out of the way of
            the items it hides, and keeps its own tooltip when folded. Hidden
            below md, where the sidebar is a drawer rather than a column.
            `flex-shrink-0` is the actual repair for the Session 20 finding
            ("at 1280x720 the collapse button covers Settings", carried as
            unfixed ever since): in a flex column a sibling with a default
            `flex-shrink: 1` gives up its own height before the scroll area
            does, so the two ended up occupying the same pixels and the last nav
            entry read as painted over. It is not the scrolling that was wrong,
            which is why the fix is here and not a smaller sidebar. */}
        <button
          onClick={toggleCollapsed}
          title={folded ? "Expand sidebar" : "Collapse sidebar"}
          aria-label={folded ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!folded}
          className={`hidden md:flex flex-shrink-0 mx-2 mb-1 items-center gap-2 rounded-lg py-2 text-xs text-gray-400 hover:bg-gray-100 hover:text-gray-800 transition-colors ${
            folded ? "justify-center px-2" : "px-3"
          }`}
        >
          <span aria-hidden className={`${folded ? "text-lg" : "text-sm"} leading-none`}>
            {folded ? "»" : "«"}
          </span>
          {!folded && "Collapse"}
        </button>

        {/* The avatar and the log-out button used to live here, and Settings sat
            in the nav above them. All three moved into the account menu in the
            page header (FB6, the operator: "settings kann hinter den account-icon
            verschwinden, führt eh schon da rein") — the avatar already linked to
            /settings/profile, so the sidebar was spending a permanent row and a
            footer on a destination that had a second door anyway.

            The header renders on every route and in every sidebar state, so
            nothing became unreachable: a collapsed sidebar, the mobile drawer
            and an account with no modules at all reach Settings the same way. */}
      </aside>

      {/* Second opener for the drawer (FB10 Teil 2b, IMP7).
          The burger lives in the page header, and the header scrolls away with
          the content on purpose (2026-08-02, the operator’s own call — the sticky
          header was removed and is not coming back). The consequence he then
          hit: halfway down a long list on a phone there is no way to the menu
          except scrolling back to the top.
          BOTTOM LEFT, not right: TaskCard puts its actions bottom-right on
          mobile, and 23-B already removed a bottom-right button from MailPage
          for exactly that collision. The drawer also comes from the left, so
          the button sits where the thing it opens will appear.
          z-20 keeps it UNDER the scrim (z-30) and the drawer (z-40): once the
          menu is open this button has no job, and it is unmounted anyway.
          The whole drawer mechanism — scrim, Escape, auto-close on navigation,
          role="dialog" — is untouched. This is only a second way in. */}
      {drawer && !navOpen && scrolledPast && (
        <button
          onClick={() => setNavOpen(true)}
          aria-label="Open menu"
          aria-expanded={false}
          /* `bg-gray-900` + `text-bg` is the pairing the toast uses, and for the
             same reason: on this theme the 900 fill is BRIGHT, so the glyph has
             to be near-black rather than white. The first cut painted the
             sidebar's own `bg-bg`/`text-gray-100` here and the audit measured
             the icon at 1.4:1 against a floor of 3 — those two tokens are
             neighbours on a surface, not a foreground/background pair. */
          className="fixed left-4 z-20 h-12 w-12 rounded-full bg-gray-900 text-bg shadow-overlay flex items-center justify-center active:scale-95 transition-transform"
          /* Above the iOS home indicator rather than under it. First use of a
             safe-area inset in this repo; `max()` keeps a sane gap on every
             device that reports 0. */
          style={{ bottom: "max(1rem, env(safe-area-inset-bottom))" }}
        >
          <span aria-hidden className="text-xl leading-none">☰</span>
        </button>
      )}

      {/* Content column. min-w-0 lets wide children (tables, card grids) shrink
          rather than pushing the flex row past the viewport — without it a full
          width page can force the whole layout to scroll sideways. */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* The extra bottom padding is the FAB's rent (FB10 Teil 2b). A fixed
            button covers whatever sits at the bottom left of the page, and the
            audit caught it doing exactly that to the theme switcher on the
            profile screen — the same occlusion class 23-B found three of. Only
            in drawer mode, because that is the only mode the button exists in.
            Padding rather than a smarter button: the content can then always be
            scrolled clear of it, on every route, including the ones nobody
            thought to check. */}
        {/* SAFE-1b: outside <main>, so it neither scrolls away nor sits under
            the sticky page header. Renders nothing while every configured
            channel is armed. */}
        <InstanceArmingBanner />
        <main
          ref={mainRef}
          className={`flex-1 min-w-0 overflow-auto p-4 sm:p-6 ${drawer ? "pb-24" : ""}`}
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
              leading={burger}
              utilities={utilities}
              onMount={registerPageHeader}
            >
              <Outlet />
            </PageHeaderSlotsProvider>
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}
