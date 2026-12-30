import { useMemo } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { MODULE_ICONS } from "@/components/NavIcons";
import type { ModuleKey } from "@/lib/types";

/** The sidebar registry, its per-user order and its per-user visibility.
 *
 *  Extracted from `Layout.tsx` in Session 23-A, when the operator moved the reorder
 *  control out of the sidebar and into the dashboard's Edit layout ("das menu:
 *  reorder menu soll auch nach 'edit dashboard' wandern"). Two components now
 *  need the same list and the same ordering rule; a second copy of either would
 *  be a second answer to "which entries does this user have, in what order".
 *
 *  Each entry names the module that backs it. Two do not:
 *
 *  - **Settings** has none. It holds the profile every user needs plus the admin
 *    screens, which are guarded by `role === "admin"` instead, so an admin who
 *    strips their own modules can always grant them back. Since FB6 it is also
 *    the one entry that cannot be HIDDEN, for exactly the same reason — see
 *    `canHide` below.
 *  - **My page** is gated by the employee link rather than by a module (D47).
 *    It lived hardcoded in `Layout.tsx` until FB6, which made it the one entry
 *    nobody could sort or hide; it is a registry entry like the rest now.
 */
export interface NavItem {
  to: string;
  label: string;
  end?: boolean;
  module?: ModuleKey;
  icon: keyof typeof MODULE_ICONS;
  /** Shown only when this login IS a personnel record (D47). */
  selfService?: boolean;
}

export const NAV_ITEMS: NavItem[] = [
  { to: "/", label: "Dashboard", end: true, module: "dashboard", icon: "dashboard" },
  // D137 (22-B feedback round): the board got its OWN key after all. The scope
  // sync had put it on `dashboard` because moving a card is a write on a task;
  // the operator asked to separate them ("würde ich trennen"), so the split came with
  // a narrow write path of its own (`PUT /tasks/{id}/board`). D48 therefore
  // holds again without an exception: one module, one nav entry.
  { to: "/board", label: "Board", module: "board", icon: "board" },
  // Named "Streams" since the 22-B feedback round (the operator: "ich finde streams
  // eh besser"). The MODULE KEY stays `collaboration` — renaming it would mean
  // rewriting every stored permission row just to change a label.
  { to: "/collaboration", label: "Streams", module: "collaboration", icon: "collaboration" },
  { to: "/mail", label: "Mail", module: "mail", icon: "mail" },
  { to: "/contacts", label: "Contacts", module: "contacts", icon: "contacts" },
  // Session 19: the knowledge base has had its own permission key since D63 but
  // no screen to open. It is a module like the others now.
  { to: "/knowledge", label: "Knowledge", module: "knowledge", icon: "knowledge" },
  { to: "/finance", label: "Finance", module: "finance", icon: "finance" },
  { to: "/rentals", label: "Rentals", module: "rentals", icon: "rentals" },
  // HK-2: for whoever cleans. The broad presets skip the key (PRESET_EXCLUDED),
  // so the office, which has the full calendar, gets no second entry.
  { to: "/housekeeping", label: "Housekeeping", module: "housekeeping", icon: "housekeeping" },
  { to: "/staff", label: "Staff", module: "staff", icon: "staff" },
  { to: "/pos", label: "POS", module: "pos", icon: "pos" },
  // Session MK-1, sending path MK-2 Teil B. Only accounts that actually hold
  // the key see this, and that is still one account — the broad presets skip
  // `marketing` (PRESET_EXCLUDED), which MK-2 was expected to lift and
  // deliberately did not: a module that can write to 92 people should not
  // arrive as a side effect of a preset. `useNav` filters on `can(item.module)`,
  // so nothing extra is needed here to keep it out of everybody else's sidebar.
  // ONE entry, and the content catalogue (SO-1) is a section inside it at
  // `/marketing/content`, reached through `MarketingNav`. It briefly had its own
  // sidebar entry; the operator’s feedback round settled that ("Content soll ein Punkt
  // innerhalb von marketing werden, nicht ein separates menu-item"), which also
  // keeps D48 intact — one module, one nav entry — and matches what the rights
  // model says, since both halves are the same permission.
  { to: "/marketing", label: "Marketing", module: "marketing", icon: "marketing" },
  { to: "/me", label: "My page", selfService: true, icon: "me" },
];

/** Whether a path belongs to a menu entry: its own screen or anything below it. */
export function isUnder(pathname: string, item: Pick<NavItem, "to" | "end">): boolean {
  return pathname === item.to || (!item.end && pathname.startsWith(`${item.to}/`));
}

/** The module whose list a record came from, or null on every other screen.
 *
 *  A record is a path with a number in it, or something being made: an invoice,
 *  a contact, the leave request of an employee. On a phone those screens show a
 *  way back instead of the app's own icons. An app on the home screen has no
 *  browser around it, so without this there would be none. */
export function moduleOfRecord(pathname: string): NavItem | null {
  if (!/\/(\d+|new)(\/|$)|\/compose$/.test(pathname)) return null;
  return NAV_ITEMS.find((item) => item.to !== "/" && isUnder(pathname, item)) ?? null;
}

/** The one entry a user must not be able to hide (FB6).
 *
 *  Settings is where modules are granted and where the profile lives. An
 *  account that hid it and had no modules would have hidden its own way back —
 *  the same argument that keeps Settings module-less in the first place. It
 *  moved into the account menu in FB6 and therefore no longer appears in
 *  `NAV_ITEMS` at all; this constant stays as the statement of the rule, so a
 *  later session that puts it back in the sidebar inherits the protection. */
export const UNHIDEABLE_PATHS = new Set(["/settings"]);

export function canHide(item: NavItem): boolean {
  return !UNHIDEABLE_PATHS.has(item.to);
}

/** Apply a saved order to the entries a user may actually see.
 *
 *  Tolerant in BOTH directions on purpose: a saved path that no longer exists
 *  is skipped, and an entry the saved order never heard of lands NEXT TO THE
 *  NEIGHBOUR IT WAS BUILT NEXT TO. That is what lets a future session add or
 *  remove a nav item without stranding anybody's saved order — the same forward
 *  compatibility the dashboard widget config has had since Session 10.
 *
 *  ⚠️ **The second half of that promise was not true until FB6.** The old
 *  comparator returned 1 for an entry with no rank and -1 for its partner,
 *  which sorts every unknown entry to the END of the list — so each new module
 *  landed at the bottom of the menu for everyone who had ever reordered, and
 *  only the built-in order of the unknowns among themselves survived. Found
 *  while building the visibility editor on top of this function; fixed here
 *  rather than by rewriting the docstring, because the promise is the one worth
 *  keeping: a new entry appears where its author put it.
 *
 *  **Neighbour, not index** — and the unit test is what forced that choice.
 *  Re-inserting at the built-in INDEX is simpler and means nothing once the
 *  user has reordered: position 5 of their list is wherever their own sorting
 *  happens to have left it. Following the predecessor keeps the statement the
 *  author actually made ("Streams goes after Board"), including when the user
 *  has dragged that predecessor to the bottom.
 */
export function applyNavOrder(items: NavItem[], order: string[] | null | undefined): NavItem[] {
  if (!order || order.length === 0) return items;
  const rank = new Map(order.map((path, index) => [path, index]));
  const result = items
    .filter((item) => rank.has(item.to))
    .sort((a, b) => rank.get(a.to)! - rank.get(b.to)!);

  // Walk the BUILT-IN list, tracking the entry each unknown follows. The
  // predecessor may itself be an unknown inserted a moment ago, so a run of new
  // entries stays together and in its authored order.
  let previous: NavItem | null = null;
  for (const item of items) {
    if (!rank.has(item.to)) {
      const after = previous ? result.indexOf(previous) : -1;
      result.splice(after + 1, 0, item);
    }
    previous = item;
  }
  return result;
}

/** Which entries this user has hidden.
 *
 *  `hidden === null` means the user has never decided, so the role default
 *  applies. An empty array means they decided and want everything — the two are
 *  deliberately different, which is why the column is nullable (see the model).
 */
export function resolveHidden(
  hidden: string[] | null | undefined,
  fallback: string[] | undefined,
): Set<string> {
  return new Set(hidden ?? fallback ?? []);
}

/** The entries this user sees, in their order, plus the editor's raw material.
 *
 *  Hiding an entry is a courtesy, not a permission — the routes and the API
 *  both check independently (RequireModule in App.tsx, require_module on the
 *  backend), and a hidden entry stays reachable by URL. `all` exists for the
 *  editor, which must be able to show what is hidden in order to bring it back:
 *  an editor fed `items` could only ever hide, never restore. */
export function useNav() {
  const { user, can, refreshUser } = useAuth();

  const permitted = useMemo(
    () =>
      NAV_ITEMS.filter((item) => {
        if (item.selfService) return (user?.employee_ids?.length ?? 0) > 0;
        return !item.module || can(item.module);
      }),
    [can, user?.employee_ids],
  );

  const hidden = useMemo(
    () => resolveHidden(user?.nav_hidden, user?.nav_hidden_default),
    [user?.nav_hidden, user?.nav_hidden_default],
  );

  // Ordered ONCE, then filtered — so hiding an entry never reshuffles the rest.
  const ordered = useMemo(
    () => applyNavOrder(permitted, user?.nav_order),
    [permitted, user?.nav_order],
  );

  const items = useMemo(
    () => ordered.filter((item) => !canHide(item) || !hidden.has(item.to)),
    [ordered, hidden],
  );

  async function saveOrder(paths: string[]) {
    await api.patch("/users/me/appearance", { nav_order: paths });
    await refreshUser();
  }

  async function saveHidden(paths: string[]) {
    await api.patch("/users/me/appearance", { nav_hidden: paths });
    await refreshUser();
  }

  /** Back to "follow my role's default" — a real state, not an empty list. */
  async function resetHidden() {
    await api.patch("/users/me/appearance", { nav_hidden_reset: true });
    await refreshUser();
  }

  return {
    items,
    /** Every entry this user MAY open, in their order, hidden ones included. */
    all: ordered,
    hidden,
    /** True while the role default applies, i.e. the user never decided. */
    usingDefault: user?.nav_hidden == null,
    saveOrder,
    saveHidden,
    resetHidden,
    hasSelfService: (user?.employee_ids?.length ?? 0) > 0,
  };
}
