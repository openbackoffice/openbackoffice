import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Person, Company, Tag } from "@/lib/types";
import TagBadge from "@/components/TagBadge";
import TenantBadge from "@/components/TenantBadge";
import ContactTypeIcon from "@/components/contact/ContactTypeIcon";
import { formatDayShort } from "@/lib/datetime";
import { useIsMobile } from "@/lib/useIsMobile";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  FilterChip,
  FilterSheet,
  Input,
  MENU_BACKDROP_Z,
  MENU_ITEM,
  MENU_Z,
  PageHeader,
  ROW,
  RowList,
  RowText,
  Segmented,
  Select,
  StickyToolbar,
  TOOLBAR_CLEARANCE,
  SkeletonList,
  SkeletonRows,
  Td,
  Th,
  cx,
} from "@/components/ui";

/* ── What the list is showing ──────────────────────────────────────
 *
 * Three kinds, multi-select (the operator, 2026-07-26). Guests used to be a
 * "show these as well" checkbox, which could never answer "show me ONLY the
 * Airbnb guests"; they are a kind of their own now, and the same click that
 * adds them can also be the only click.
 *
 * Guests are people carrying the "Guest" tag, so "People" means people who are
 * NOT guests. Otherwise the default view would drag every guest in with it,
 * which is the thing the old checkbox existed to prevent. */
type Kind = "people" | "companies" | "guests";

const ALL_KINDS: readonly Kind[] = ["people", "companies", "guests"];
// FB2 — the operator: "standard-filter: all". The old default (people + companies)
// excluded guests to keep the list from drowning in seasonal rentals, but that
// answer moved to a separate switch: guests carry the "Guest" tag and are still
// visible without ticking their box off — the case for excluding them is now
// specific, not the default.
const DEFAULT_KINDS: readonly Kind[] = ALL_KINDS;

const GUEST_TAG = "Guest";

type View = "cards" | "list";

/** On a phone one tab at a time, not three boxes to tick. Several at once (from
 *  a link, or set on the desktop) leaves no tab marked, and the filter icon
 *  says that something is being left out. */
const TABS: { value: string; label: string; kinds: readonly Kind[] }[] = [
  { value: "all", label: "All", kinds: ALL_KINDS },
  { value: "people", label: "People", kinds: ["people"] },
  { value: "companies", label: "Companies", kinds: ["companies"] },
  { value: "guests", label: "Guests", kinds: ["guests"] },
];

const SORT_OPTIONS = [
  { value: "recent", label: "Recently active" },
  { value: "name", label: "Name A-Z" },
  { value: "name_desc", label: "Name Z-A" },
] as const;

/* The default lives in ONE place, and that is the whole point of the constant.
 *
 * "Recently active" became the default in FB8 ("wichtigste einträge zuoberst"),
 * and the switch to it is where this screen had a trap waiting: the literal
 * "name" stood in TWO places meaning "this is the default, drop the param" —
 * once when reading and once when writing. Changing only the reader gives a
 * dropdown whose "Name A-Z" option deletes the parameter and therefore falls
 * straight back to "Recently active", i.e. an option that cannot be selected.
 * Old bookmarks carrying ?sort=name keep working either way. */
const DEFAULT_SORT = "recent";

/* What the preview line says in front of the text. Kept next to the sort
 * because they answer the same question — the order and the reason for it. */
const ACTIVITY_LABELS: Record<string, string> = {
  note: "New note",
  mail: "Mail",
  invoice: "Invoice",
  incoming_invoice: "Supplier invoice",
  task: "Task",
  booking: "Booking",
  kb_link: "Document",
};

function activityText(
  kind: string | null,
  label: string | null,
  at: string | null,
): string | null {
  if (!kind || !at) return null;
  const head = ACTIVITY_LABELS[kind] ?? "Activity";
  // Only notes carry a label today. Without one the line still earns its place
  // by naming WHAT happened and WHEN — "Invoice · 03 Sept" is a useful answer.
  return label ? `${head}: ${label}` : head;
}

/* The URL has to be able to say three different things, the same three the
 * finance status filter says (D65):
 *
 *   no `show` param      the default, people and companies
 *   `show=guests`        exactly these
 *   `show=none`          deliberately nothing, reachable by switching every
 *                        chip off, and it has to survive a reload
 *
 * A value that survives from an older link parses to an empty set and would
 * silently show nothing; it falls back to the default instead. */
const NONE = "none";

function parseShowParam(raw: string | null, legacyTab: string | null): Kind[] {
  if (raw === null) {
    // Links written before the chips existed: ?tab=persons|companies|all. The
    // old "all" never included guests, so it maps to the new default.
    if (legacyTab === "persons") return ["people"];
    if (legacyTab === "companies") return ["companies"];
    return [...DEFAULT_KINDS];
  }
  if (raw === NONE) return [];
  const picked = raw.split(",").filter((k): k is Kind => (ALL_KINDS as readonly string[]).includes(k));
  return picked.length > 0 ? picked : [...DEFAULT_KINDS];
}

function serialiseShowParam(selected: Kind[]): string {
  if (selected.length === 0) return NONE;
  const isDefault =
    selected.length === DEFAULT_KINDS.length && DEFAULT_KINDS.every((k) => selected.includes(k));
  if (isDefault) return ""; // the default state keeps the URL clean
  // Fixed order, so the URL does not depend on the order the chips were clicked.
  return ALL_KINDS.filter((k) => selected.includes(k)).join(",");
}

function sameSet(a: readonly Kind[], b: readonly Kind[]): boolean {
  return a.length === b.length && a.every((k) => b.includes(k));
}

/* The counting chip moved to @/components/ui in 23-B — it too was one of two
 * identical copies (the other in FinancePage). The touch pass had to raise its
 * height in both, which is when a duplicate stops being a tidiness question.
 *
 * StickyToolbar and TOOLBAR_CLEARANCE moved there in 14-C for the same reason,
 * after staff and rentals needed a third copy. */

/** Kind checkbox for the toolbar (FB2).
 *
 * A plain `<label><input type="checkbox">` and its count. Rendered inline so
 * the toolbar reads as ONE row on desktop rather than a chip strip above a
 * control strip; the tick is what carries the state, which reads as a filter
 * that inverts rather than as a button that jumps between colours. Same touch
 * target as the input beside it.
 */
function KindCheckbox({
  label,
  count,
  checked,
  onChange,
  title,
}: {
  label: string;
  count: number;
  checked: boolean;
  onChange: () => void;
  title?: string;
}) {
  return (
    <label
      title={title}
      className="inline-flex items-center gap-1.5 text-sm text-gray-700 cursor-pointer select-none min-h-9"
    >
      <input
        type="checkbox"
        checked={checked}
        onChange={onChange}
        className="w-4 h-4 rounded border-border-strong text-accent-fill focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
      />
      <span>{label}</span>
      <span className="text-xs text-gray-400 tabular-nums">{count}</span>
    </label>
  );
}

/* ── One mixed list ────────────────────────────────────────────────
 *
 * People and companies used to sit in two separate blocks with a heading each.
 * They are interleaved alphabetically now (the operator, 2026-07-26) and told apart
 * by their icon, because you look someone up by name and not by which of the
 * two tables they happen to live in. */
/* `activityAt` is hoisted onto the union rather than read per branch inside the
 * comparator (FB8). Both branches could answer it — Person and Company each
 * carry `last_activity_at` and `created_at` — but a sort function that has to
 * know which kind it is holding is a sort function that will one day handle one
 * of them differently by accident. */
type Entry = {
  id: number;
  label: string;
  /** Epoch ms. `last_activity_at` when there is any, otherwise the contact's
   *  OWN creation date — the same fallback `collaboration.py:706` uses for a
   *  channel nobody has posted in, and for the same reason: nothing should
   *  stick to the bottom of the list for ever. Deliberately `created_at` and
   *  not `updated_at`, or the list would carry two different orders for one
   *  set of rows. */
  activityAt: number;
} & (
  | { kind: "person"; person: Person }
  | { kind: "company"; company: Company }
);

function activityAtOf(row: {
  last_activity_at: string | null;
  created_at: string;
}): number {
  return new Date(row.last_activity_at ?? row.created_at).getTime();
}

function entryKey(e: Entry) {
  return `${e.kind}-${e.id}`;
}

function ContactLine({ children }: { children: React.ReactNode }) {
  return <p className="text-xs text-gray-400 truncate">{children}</p>;
}

function DeactivatedBadge() {
  return <Badge tone="neutral">Deactivated</Badge>;
}

/* The preview line (FB8, the operator: "mit kleinem preview in der contac-kachel
 * (new note: xy)").
 *
 * It is another ContactLine, not a component of its own — the card's rule is
 * that only filled fields take a row, and this is one more filled field.
 * Returns null when there is nothing to say, so a contact with no history keeps
 * a compact card instead of growing an empty row. */
function ActivityLine({
  row,
}: {
  row: { last_activity_kind: string | null; last_activity_label: string | null; last_activity_at: string | null };
}) {
  const text = activityText(row.last_activity_kind, row.last_activity_label, row.last_activity_at);
  if (!text) return null;
  return (
    <ContactLine>
      <span className="text-gray-500">{text}</span>
    </ContactLine>
  );
}

/* Cards render only what is actually filled in — the CRM card UX from
 * scoping-decisions ("View-Mode: nur Felder mit Werten"). the operator 2026-07-25:
 * "Gepflegte Information auf der Kachel sichtbar machen … zeigt email, telefon,
 * zugehörige personen. Das soll in beide richtungen funktionieren." */
function PersonCard({ p }: { p: Person }) {
  return (
    <Card className={"hover:border-border-strong transition-colors"}>
      <Link to={`/contacts/persons/${p.id}`} className="block p-3 rounded-xl space-y-2">
        <div className="flex items-start gap-3">
          <ContactTypeIcon kind="person" />
          <div className="min-w-0">
            <p className="text-sm font-medium text-gray-900 truncate">
              {p.first_name} {p.last_name}
            </p>
            {/* Email and phone are two separate lines: before, the phone only
                showed when there was no email, which hid the one number
                someone actually needs. A guest booked through Airbnb now has
                neither, which is exactly why nothing here is mandatory. */}
            {p.primary_email && <ContactLine>{p.primary_email}</ContactLine>}
            {p.phone && <ContactLine>{p.phone}</ContactLine>}
            <ActivityLine row={p} />
          </div>
        </div>

        {/* The other direction of the company card's people list. */}
        {p.companies.length > 0 && (
          <div className="border-t border-border pt-2 space-y-0.5">
            {p.companies.map((c) => (
              <p key={c.id} className="text-xs text-gray-500 truncate">
                {c.role && <span className="text-gray-400">{c.role} · </span>}
                {c.name}
              </p>
            ))}
          </div>
        )}

        <div className="flex flex-wrap gap-1 items-center">
          <TenantBadge tenantId={p.tenant_id} short />
          {p.is_archived && <DeactivatedBadge />}
          {p.tags.map((t) => (
            <TagBadge key={t.id} tag={t} />
          ))}
        </div>
      </Link>
    </Card>
  );
}

function CompanyCard({ c }: { c: Company }) {
  const archived = c.status === "archived";
  // Guarded on person_count, not people.length: `people` lists only ACTIVE
  // contacts, so a company whose sole contact is deactivated would otherwise
  // show nothing at all. The count is the honest number either way.
  const hidden = c.person_count - c.people.length;
  return (
    <Card className={"hover:border-border-strong transition-colors"}>
      <Link to={`/contacts/companies/${c.id}`} className="block p-3 rounded-xl space-y-2">
        <div className="flex items-start gap-3">
          <ContactTypeIcon kind="company" />
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium text-gray-900 truncate">{c.name}</p>
            {c.industry && <ContactLine>{c.industry}</ContactLine>}
            {c.primary_email && <ContactLine>{c.primary_email}</ContactLine>}
            {c.phone && <ContactLine>{c.phone}</ContactLine>}
            <ActivityLine row={c} />
          </div>
        </div>

        {c.person_count > 0 && (
          <div className="border-t border-border pt-2 space-y-0.5">
            {c.people.map((p) => (
              <p key={p.id} className="text-xs text-gray-500 truncate">
                {p.first_name} {p.last_name}
                {p.role && <span className="text-gray-400"> · {p.role}</span>}
              </p>
            ))}
            {hidden > 0 && (
              <p className="text-xs text-gray-400">
                {c.people.length === 0
                  ? `${hidden} ${hidden === 1 ? "person" : "people"}, deactivated`
                  : `+${hidden} more`}
              </p>
            )}
          </div>
        )}

        <div className="flex flex-wrap gap-1 items-center">
          <TenantBadge tenantId={c.tenant_id} short />
          {archived && <DeactivatedBadge />}
          {c.tags.map((t) => (
            <TagBadge key={t.id} tag={t} />
          ))}
        </div>
      </Link>
    </Card>
  );
}

/** One contact on a phone: who, and the last thing that happened. Without any
 *  history the address or the number, whichever there is. */
function ContactRow({ e }: { e: Entry }) {
  const row = e.kind === "person" ? e.person : e.company;
  const archived = e.kind === "person" ? e.person.is_archived : e.company.status === "archived";
  const facts =
    e.kind === "person"
      ? e.person.companies.map((c) => c.name).join(", ")
      : e.company.people.map((p) => `${p.first_name} ${p.last_name}`).join(", ");
  return (
    <Link to={e.kind === "person" ? `/contacts/persons/${e.id}` : `/contacts/companies/${e.id}`} className={ROW}>
      <ContactTypeIcon kind={e.kind} />
      <RowText
        title={e.label}
        aside={
          row.last_activity_at && (
            <span className="text-xs text-gray-500">{formatDayShort(row.last_activity_at)}</span>
          )
        }
        sub={
          activityText(row.last_activity_kind, row.last_activity_label, row.last_activity_at) ||
          facts || row.primary_email || row.phone || (e.kind === "person" ? "Person" : "Company")
        }
        subAside={archived && "Deactivated"}
      />
    </Link>
  );
}

/* What a desktop shows unless somebody prefers the cards (the operator 2026-07-26,
 * the default since MOB-MAIL). A table is quick to read down a column: who has
 * no phone number, who belongs to which company. Both kinds share the columns,
 * so the list stays one list. */
function ContactTable({ entries }: { entries: Entry[] }) {
  return (
    <Card className="overflow-hidden">
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr>
              <Th>Name</Th>
              <Th>Email</Th>
              <Th>Phone</Th>
              <Th className="hidden 2xl:table-cell">Company</Th>
              <Th className="hidden 2xl:table-cell">Tags</Th>
              {/* FB8: without this the table would sort by something that
                  appears nowhere in it — the reader would see rows move and
                  have no way to tell why. */}
              <Th>Last activity</Th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => {
              const archived = e.kind === "person" ? e.person.is_archived : e.company.status === "archived";
              const row = e.kind === "person" ? e.person : e.company;
              const belongsTo =
                e.kind === "person"
                  ? e.person.companies.map((c) => c.name).join(", ")
                  : e.company.person_count > 0
                    ? `${e.company.person_count} ${e.company.person_count === 1 ? "person" : "people"}`
                    : "";
              return (
                <tr
                  key={entryKey(e)}
                  className={"hover:bg-card-raised transition-colors"}
                >
                  <Td className="max-w-56">
                    <span className="flex items-center gap-2 min-w-0">
                      <ContactTypeIcon kind={e.kind} size="sm" />
                      <span className="min-w-0">
                        <Link
                          to={
                            e.kind === "person"
                              ? `/contacts/persons/${e.id}`
                              : `/contacts/companies/${e.id}`
                          }
                          className="block font-medium text-gray-900 hover:text-accent-700 truncate"
                        >
                          {e.label}
                        </Link>
                        {belongsTo && <span className="block truncate text-xs text-gray-500">{belongsTo}</span>}
                      </span>
                      {archived && (
                        <span className="text-xs text-gray-400 flex-shrink-0">deactivated</span>
                      )}
                    </span>
                  </Td>
                  <Td className="max-w-56 truncate text-gray-500">{row.primary_email}</Td>
                  <Td className="whitespace-nowrap text-gray-500">{row.phone}</Td>
                  <Td className="hidden 2xl:table-cell">
                    <TenantBadge tenantId={row.tenant_id} short />
                  </Td>
                  <Td className="hidden 2xl:table-cell">
                    <span className="flex flex-wrap gap-1">
                      {row.tags.map((t) => (
                        <TagBadge key={t.id} tag={t} />
                      ))}
                    </span>
                  </Td>
                  <Td className="max-w-56 truncate whitespace-nowrap text-gray-500">
                    {row.last_activity_at
                      ? `${ACTIVITY_LABELS[row.last_activity_kind ?? ""] ?? "Activity"} · ${formatDayShort(row.last_activity_at)}`
                      : ""}
                  </Td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

/* ── New-button ────────────────────────────────────────────────── */

/* The z-index story that used to be written out here moved into
 * `components/ui` in 23-D, when Streams needed the same knowledge for its
 * channel actions. This menu is DESTINATIONS rather than actions, so it keeps
 * its own `<Link>`s and borrows only the layering and the row styling —
 * `OverflowMenu` cannot hand out links without pulling the router into the
 * primitives. */

function NewButton() {
  const [open, setOpen] = useState(false);
  return (
    <div className="relative" data-action-menu>
      <Button variant="primary" icon="plus" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        New contact
      </Button>
      {open && (
        <>
          <div className={cx("fixed inset-0", MENU_BACKDROP_Z)} onClick={() => setOpen(false)} />
          <div
            // `role="menu"` is the right semantics for a list of destinations
            // reached from a button, and it is also how this popover tells the
            // audit that what it covers, it covers on purpose (23-D).
            role="menu"
            aria-label="New contact"
            className={cx(
              "absolute right-0 mt-1 w-44 bg-card-raised border border-border rounded-lg shadow-overlay overflow-hidden py-1",
              // Above the button that hangs over the bar on a phone.
              "max-md:fixed max-md:right-4 max-md:bottom-[calc(var(--bar-h)+4rem)] max-md:visible",
              MENU_Z,
            )}
          >
            <Link
              to="/contacts/persons/new"
              className={MENU_ITEM}
              role="menuitem"
              onClick={() => setOpen(false)}
            >
              Person
            </Link>
            <Link
              to="/contacts/companies/new"
              className={MENU_ITEM}
              role="menuitem"
              onClick={() => setOpen(false)}
            >
              Company
            </Link>
          </div>
        </>
      )}
    </div>
  );
}

/* ── Main page ─────────────────────────────────────────────────── */

// D51: lists run the full width, up to five card columns.
const GRID = "grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-3";

function isGuest(p: Person): boolean {
  return p.tags.some((t: Tag) => t.name === GUEST_TAG);
}

export default function ContactsPage() {
  const [params, setParams] = useSearchParams();
  const selected = parseShowParam(params.get("show"), params.get("tab"));
  const search = params.get("search") ?? "";
  const showDeactivated = params.get("deactivated") === "1";
  const sort = params.get("sort") ?? DEFAULT_SORT;
  const view: View = params.get("view") === "cards" ? "cards" : "list";
  const isMobile = useIsMobile();

  function setParam(key: string, value: string) {
    setParams((p) => {
      if (value) p.set(key, value);
      else p.delete(key);
      // The legacy tab param is answered by `show` from here on; leaving it
      // behind would keep overruling the chips on the next reload.
      if (key === "show") p.delete("tab");
      return p;
    });
  }

  function setKinds(next: Kind[]) {
    setParam("show", serialiseShowParam(next));
  }

  function toggleKind(k: Kind) {
    setKinds(selected.includes(k) ? selected.filter((x) => x !== k) : [...selected, k]);
  }

  // Search always spans deactivated contacts (Test-Protokoll 2026-07-10, row 12);
  // plain browsing only includes them via the Deactivated chip.
  const includeArchived = showDeactivated || !!search;

  // Both lists are fetched whole and split here rather than filtered by the
  // server. That is what lets each chip carry a count that describes the
  // WHOLE set instead of the current filtering — the finance rule, so the
  // numbers never move under the finger that is clicking them.
  const personQuery = useQuery<Person[]>({
    queryKey: ["persons", search, includeArchived],
    queryFn: () =>
      api
        .get("/persons", {
          params: { search: search || undefined, include_archived: includeArchived || undefined },
        })
        .then((r) => r.data),
  });

  const companyQuery = useQuery<Company[]>({
    queryKey: ["companies", search, includeArchived],
    queryFn: () =>
      api
        .get("/companies", {
          params: { search: search || undefined, include_archived: includeArchived || undefined },
        })
        .then((r) => r.data),
  });

  const isLoading = personQuery.isLoading || companyQuery.isLoading;
  const isError = personQuery.isError || companyQuery.isError;

  const counts = useMemo(() => {
    const persons = personQuery.data ?? [];
    const guests = persons.filter(isGuest).length;
    return {
      people: persons.length - guests,
      guests,
      companies: (companyQuery.data ?? []).length,
    };
  }, [personQuery.data, companyQuery.data]);

  const entries = useMemo(() => {
    const out: Entry[] = [];
    for (const p of personQuery.data ?? []) {
      const guest = isGuest(p);
      if (guest ? !selected.includes("guests") : !selected.includes("people")) continue;
      out.push({
        kind: "person", id: p.id, label: `${p.first_name} ${p.last_name}`.trim(),
        person: p, activityAt: activityAtOf(p),
      });
    }
    if (selected.includes("companies")) {
      for (const c of companyQuery.data ?? []) {
        out.push({
          kind: "company", id: c.id, label: c.name,
          company: c, activityAt: activityAtOf(c),
        });
      }
    }
    // Sorted by the label that is actually on screen, because that is what the
    // eye scans down in a mixed list.
    const byLabel = (a: Entry, b: Entry) => a.label.localeCompare(b.label);
    if (sort === "recent") {
      // Newest first. Ties fall back to the name so the order is stable rather
      // than whatever the two queries happened to return.
      out.sort((a, b) => b.activityAt - a.activityAt || byLabel(a, b));
    } else {
      out.sort(sort === "name_desc" ? (a, b) => byLabel(b, a) : byLabel);
    }
    return out;
  }, [personQuery.data, companyQuery.data, selected, sort]);

  const isDefaultShow = sameSet(selected, DEFAULT_KINDS);
  const hasFilters = Boolean(search || showDeactivated || !isDefaultShow);
  const tab = TABS.find((t) => sameSet(t.kinds, selected))?.value ?? "";
  // What is visible outside the sheet on a phone (the tab, the search field) is
  // not counted there. The kind selection counts as ONE when it is not the default (any box off),
  // not as three — the badge answers "how much am I hiding", and three would
  // read as alarming for a single untick.
  const activeFilterCount =
    (isDefaultShow || (isMobile && tab) ? 0 : 1) + (showDeactivated ? 1 : 0) + (search && !isMobile ? 1 : 0);

  return (
    // No `space-y-4` here (the operator 2026-08-02, comparing this screen with
    // Rentals): the gap stacked ON TOP of `TOOLBAR_CLEARANCE` and left 28px of
    // nothing between the header rule and the filters. Rentals looks tighter
    // only because its equivalent space is FILLED — by the module nav — so the
    // difference read as wasted room rather than as breathing room. The
    // clearance below is the padding the sticky toolbar genuinely needs; the
    // extra 16 were an accident of two spacing systems meeting.
    <div>
      <PageHeader title="Contacts" actions={<NewButton />} />

      <div className={cx("space-y-4 max-md:mt-4", TOOLBAR_CLEARANCE)}>
        <StickyToolbar>
          {isMobile && (
            <div className="space-y-2">
              <Input
                type="search"
                placeholder="Search name, email or phone"
                aria-label="Search contacts"
                value={search}
                onChange={(e) => setParam("search", e.target.value)}
              />
              <Segmented
                tabs
                ariaLabel="Kind of contact"
                value={tab}
                options={TABS}
                onChange={(v) => setKinds([...(TABS.find((t) => t.value === v)?.kinds ?? ALL_KINDS)])}
              />
            </div>
          )}
          {/* D160. The contiguous case the primitive was written for: every
              control in this toolbar is a filter, they are already siblings,
              and "New" lives in the PageHeader — so ONE wrapper does it and the
              desktop tree is untouched (above md `FilterSheet` renders its
              children and nothing else). Finance needed the explicit two-branch
              form instead; see the comment there. */}
          <FilterSheet activeCount={activeFilterCount}>
          {/* FB2 — ONE row, at the height of the search box: the three kind
              checkboxes, the search, the sort, the layout toggle. The old
              two-row layout put chips above and controls below, which read as a
              status strip the operator would only click through to. Deactivated is a
              chip because it is a MODE and not a kind — the natural language is
              "and also show deactivated", not "one of {people, companies,
              guests, deactivated}". "Show default" is gone: with `all` as the
              default, "reset" is one right-click on each ticked box away. */}
          <div className="flex items-center gap-3 flex-wrap">
            {!isMobile && <div className="flex items-center gap-4 flex-wrap">
              <KindCheckbox
                label="People"
                count={counts.people}
                checked={selected.includes("people")}
                onChange={() => toggleKind("people")}
                title="Contacts who are not rental guests"
              />
              <KindCheckbox
                label="Companies"
                count={counts.companies}
                checked={selected.includes("companies")}
                onChange={() => toggleKind("companies")}
              />
              <KindCheckbox
                label="Guests"
                count={counts.guests}
                checked={selected.includes("guests")}
                onChange={() => toggleKind("guests")}
                title="People tagged as rental guests"
              />
            </div>}
            {/* `fluid` because `dense` alone sets w-auto, which Tailwind emits
                after w-64 — the box would shrink to the input's default
                character count and clip the placeholder. */}
            {!isMobile && <Input
              dense
              fluid
              type="search"
              placeholder="Search name, email or phone"
              value={search}
              onChange={(e) => setParam("search", e.target.value)}
              className="w-64"
            />}
            <Select
              dense
              value={sort}
              onChange={(e) =>
                setParam("sort", e.target.value === DEFAULT_SORT ? "" : e.target.value)
              }
              title="Sort order"
            >
              {SORT_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </Select>
            {!isMobile && <Segmented
              value={view}
              options={[
                { value: "list", label: "List" },
                { value: "cards", label: "Cards" },
              ]}
              onChange={(v) => setParam("view", v === "list" ? "" : v)}
              size="sm"
              ariaLabel="Layout"
            />}
            <FilterChip
              label="Deactivated"
              active={showDeactivated}
              onToggle={() => setParam("deactivated", showDeactivated ? "" : "1")}
              title="Include contacts that have been deactivated"
            />
            {!isLoading && !isError && (
              <span className="text-xs text-gray-400 tabular-nums ml-auto">
                {entries.length} result{entries.length !== 1 ? "s" : ""}
              </span>
            )}
            {search && (
              <span className="text-xs text-gray-400">
                Search covers deactivated contacts too.
              </span>
            )}
          </div>
          </FilterSheet>
        </StickyToolbar>

        {isLoading ? (
          // In the shape the rows will take, so the page settles instead of
          // jumping from one centred line to a list (23-C).
          isMobile ? <SkeletonRows /> : <SkeletonList rows={8} variant={view === "list" ? "row" : "card"} />
        ) : isError ? (
          <EmptyState title="Could not load contacts." hint="Check your connection and try reloading." />
        ) : entries.length === 0 ? (
          <EmptyState
            title={
              selected.length === 0
                ? "Nothing selected."
                : search
                  ? `No results for "${search}".`
                  : "No contacts yet."
            }
            hint={selected.length === 0 ? "Switch at least one of the chips back on." : undefined}
            action={
              hasFilters ? (
                <Button
                  onClick={() =>
                    setParams((p) => {
                      ["search", "deactivated", "show", "tab"].forEach((k) => p.delete(k));
                      return p;
                    })
                  }
                >
                  Clear filters
                </Button>
              ) : (
                <Link to="/contacts/persons/new">
                  <Button variant="primary">Add the first person</Button>
                </Link>
              )
            }
          />
        ) : isMobile ? (
          <RowList label="Contacts">
            {entries.map((e) => (
              <li key={entryKey(e)}>
                <ContactRow e={e} />
              </li>
            ))}
          </RowList>
        ) : view === "list" ? (
          <ContactTable entries={entries} />
        ) : (
          <div className={GRID}>
            {entries.map((e) =>
              e.kind === "person" ? (
                <PersonCard key={entryKey(e)} p={e.person} />
              ) : (
                <CompanyCard key={entryKey(e)} c={e.company} />
              ),
            )}
          </div>
        )}
      </div>
    </div>
  );
}
