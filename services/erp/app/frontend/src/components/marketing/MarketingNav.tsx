import ModuleNav from "@/components/ModuleNav";
import ActiveCompanySwitcher from "@/components/ActiveCompanySwitcher";

/** Sub-navigation inside the Marketing module (the operator’s feedback round, SO-1:
 *  "Content soll ein Punkt innerhalb von marketing werden, nicht ein separates
 *  menu-item").
 *
 *  SO-1 first shipped `/content` as its own sidebar entry — two entries on one
 *  module key, which bent D48 ("one module, one nav entry") rather than
 *  splitting the key the way the board did in D137. the operator’s answer settles it
 *  in the other direction: one sidebar entry, sections inside. That is also
 *  what the rights model actually says, since both halves are the same
 *  permission and cannot be granted apart.
 *
 *  `ModuleNav` and not `Segmented`, and the difference is not cosmetic — these
 *  are LINKS, so `/marketing/content` is a real URL you can bookmark, send or
 *  land on directly. The filters live in the query string for the same reason.
 *
 *  THE COMPANY SWITCHER, AND WHY IT IS HERE RATHER THAN AN AUTOMATIC SWITCH
 *  -----------------------------------------------------------------------
 *  ⚠️ **Because a hand-written post kept landing under the wrong company, and
 *  nothing on this screen said which one was active.** Measured on production
 *  after the first two ERP posts (2026-08-23): the whole catalogue — 9 `bot`
 *  and 33 `import` entries — sits under tenant B, while both entries written in
 *  the composer sit under tenant A. No bug: `create_draft` takes the company
 *  from `user.default_tenant_id`, the ACTIVE one, and that happened to be tenant A.
 *  Both went out on tenant B's channels anyway, because the channel tokens hang
 *  on the bot rather than on a tenant. So the catalogue split in two without
 *  anybody deciding it.
 *
 *  ⚠️ **What that does NOT cause, measured rather than assumed:** the composer
 *  does not go blank under the other company. `tenant_scope` filters on every
 *  company the VIEWER may hold, not on the active one, so somebody holding both
 *  sees both companies' entries and both companies' tags whichever is active.
 *  The first version of this comment claimed an empty tag strip under tenant A;
 *  that was inferred from the seed being tenant B-only and is wrong — measured at
 *  26 tags with tenant A active. The real consequence is narrower and slower: a
 *  person who holds ONLY tenant B cannot see those two entries at all, and the
 *  catalogue's own model documents itself as tenant B-only while the data no
 *  longer is.
 *
 *  the operator asked for Marketing to switch to tenant B by itself. That is three
 *  lines and it was NOT built, for a reason that is on record one file over:
 *  the switcher writes `user.default_tenant_id`, the PROFILE default, and
 *  `ActiveCompanySwitcher`'s docstring holds the operator’s own FB10 decision to keep
 *  ONE meaning of "active company" rather than a module-local second one. An
 *  automatic switch on entering the module would write that global default as a
 *  side effect of navigation and **outlive the visit** — walk from here into
 *  Finance and you are on tenant B there too, without having chosen it, and with
 *  no toast and no one-click undo. That is the FB10 surprise again, minus the
 *  two things that made it survivable.
 *
 *  The switcher solves the actual problem more cheaply than the automation
 *  would, because it is the READOUT as well as the control: it is a `Select`
 *  bound to the active company, so opening Marketing now shows which company a
 *  draft will be filed under, and fixing it is one click. Same shape as
 *  `StaffNav` and `PosNav`, which is the third reason — a third variant of this
 *  row would be the duplicate FB10 collapsed.
 *
 *  ⚠️ What this still does NOT cover: an EXISTING draft saved under a different
 *  company than the one currently active. The switcher shows what is active,
 *  not what that row carries. Items 103 and 104 are exactly that case.
 */
export default function MarketingNav() {
  const links = [
    // `end` because `/marketing` is the section root and would otherwise stay
    // active while `/marketing/content` is open.
    { to: "/marketing", label: "Newsletter", end: true },
    { to: "/marketing/content", label: "Content" },
  ];

  // Same row shape as StaffNav and PosNav, fixed height on both sides so the
  // sub-menu does not jump between pages (the bug 14-C measured away).
  return (
    <div className="flex items-center justify-between flex-wrap gap-3">
      <ModuleNav ariaLabel="Marketing sections" links={links} />
      <ActiveCompanySwitcher />
    </div>
  );
}
