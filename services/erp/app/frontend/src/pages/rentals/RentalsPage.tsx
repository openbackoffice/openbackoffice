import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, Property, PropertyRoi, RoiSummary } from "@/lib/types";
import TenantBadge, { useTenantCurrency } from "@/components/TenantBadge";
import { RentalsShell } from "@/components/rentals/RentalsNav";
import { Badge, Button, Card, EmptyState, Eyebrow, FilterSheet, Input, SkeletonList, StickyToolbar, TOOLBAR_CLEARANCE, TOUCH_TARGET, buttonClass, cx } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";
import { formatDate } from "@/lib/staffFormat";
import { formatWithSign, instanceCurrency } from "@/lib/regional";
import { formatPct } from "@/lib/rentalsFormat";

// Cards only (scope-sync 2026-07-20): with 1–3 units a table would be empty —
// the cards carry the ROI line instead.
//
// 14-C (the operator 2026-07-27): the tiles got BIG — three fill the width, they grew
// vertically, and each one lists its own upcoming guests. There will only be
// three rentals for now, so the screen real estate belongs to them.

function PortfolioTile({ label, value, accent = false }: { label: string; value: string; accent?: boolean }) {
  return (
    <Card className="px-4 py-2 min-w-0">
      <Eyebrow>{label}</Eyebrow>
      {/* `truncate` + the full figure in `title` is the 14-B rule the shared
          `Stat` primitive already follows: a number that breaks its column is
          worse than one that ends in an ellipsis. This local tile predates the
          primitive and was the only place a ZAR amount could still push its
          card sideways — visible at the 150% text scale. */}
      <p
        title={value}
        className={cx("text-base font-semibold tabular-nums truncate", accent ? "text-accent-500" : "text-gray-900")}
      >
        {value}
      </p>
    </Card>
  );
}

// Three, not four (Durchspiel 2026-08-15). The fourth row cost ~40px on every
// busy card, and the operator’s ask was to see ALL rentals at once — the "+ N more"
// link below the list already carries the rest, and it is one click away.
const UPCOMING_PER_CARD = 3;

/* Four shared bands from md up (the operator 2026-10-11: "die Gäste auf gleicher
 * Höhe und die Financials bei beiden unten"). Every item in the card grid
 * spans four implicit rows and lays its own content onto them with
 * `grid-rows-subgrid`, so the bands are as tall as the tallest entry in the
 * same visual row:
 *
 *   band   building section              standalone rental
 *   1      name · units · address        name · facts
 *   2      unit cards: name · facts      address
 *   3      unit cards: guests            guests
 *   4      building finances             finances
 *
 * Before this, a building put its money in the header and its units' guests
 * started a whole header lower than a standalone rental's, whose money sat at
 * the foot. Equal heights used to be a reserved `min-h` per guest count (D60);
 * the shared bands do that job exactly and at every text scale.
 *
 * Below md there is one column, nothing sits side by side, and the subgrid is
 * switched off: stacked units inside a two-band subgrid would have nowhere to
 * go but on top of each other.
 *
 * The cards and sections are grids themselves now, and every one of them names
 * `grid-cols-1` (= `minmax(0,1fr)`): an implicit `auto` column grows to the
 * widest nowrap content inside it, and at 375px that put a 541px unit card
 * into a 343px building (measured while building this). */
const CARD_BANDS = "md:row-span-4 md:grid-rows-subgrid";

/** How many columns a building section claims in the shared grid, and how many
 *  its own units grid lays out. Static class names on purpose — Tailwind reads
 *  the source, so a computed `col-span-${n}` produces no CSS at all.
 *
 *  Below `md` everything is one column and the span is dropped: `auto-fit`
 *  gives a single track there, and an item spanning two would create an
 *  implicit one and make the page scroll sideways — the 23-B/23-D failure mode.
 */
const SPAN_BY_UNITS = ["", "md:col-span-1", "md:col-span-2", "md:col-span-3"];
const UNIT_COLS = ["", "md:grid-cols-1", "md:grid-cols-2", "md:grid-cols-3"];
const MAX_INLINE_UNITS = 3;

/** Net and ROI of one rental or one building, the same line in both places. */
function RoiLine({ roi, tenantId, inactive }: { roi?: PropertyRoi; tenantId: number; inactive: boolean }) {
  const currencyOf = useTenantCurrency();
  return (
    <div className="flex items-center gap-3 text-xs text-gray-500 pt-2 border-t border-border">
      {roi && Number(roi.total_investment) > 0 ? (
        <>
          <span className="tabular-nums">Net {formatWithSign(roi.net_result, currencyOf(tenantId))}</span>
          <span className="text-gray-400">·</span>
          <span className="tabular-nums">ROI {formatPct(roi.roi_pct)}</span>
          {roi.annualized_roi_pct !== null && (
            <span className="text-gray-400 tabular-nums">({formatPct(roi.annualized_roi_pct)}/yr)</span>
          )}
        </>
      ) : (
        <span className="text-gray-400">No investment recorded yet</span>
      )}
      {inactive && <Badge tone="neutral" className="ml-auto">Inactive</Badge>}
    </div>
  );
}

function PropertyCard({ p, roi, stays, variant }: {
  p: Property;
  roi?: PropertyRoi;
  stays: Booking[];
  /** `standalone`: a rental of its own, on all four bands with its ROI at the
   *  foot. `unit`: a card inside a building section, on bands 2 and 3 only,
   *  because finances are kept per building (Session RS, A.4) and
   *  `/roi/summary` deliberately returns no row for a unit. Its building's
   *  footer carries the money instead. */
  variant: "standalone" | "unit";
}) {
  const facts = [
    p.type,
    p.bedrooms != null ? `${p.bedrooms} bed${p.bedrooms !== 1 ? "s" : ""}` : null,
    p.max_guests != null ? `up to ${p.max_guests} guests` : null,
  ].filter(Boolean);
  const shown = stays.slice(0, UPCOMING_PER_CARD);
  const more = stays.length - shown.length;
  const todayIso = new Date().toISOString().slice(0, 10);
  const isUnit = variant === "unit";
  // Inside a building group the address is already in the header, and an
  // inherited one is BY DEFINITION the same string — printing it on every unit
  // repeated it three times in one block (browser check, Session RS). A unit
  // with an address of its own still shows it, because then it genuinely
  // differs.
  const address = p.address && !(isUnit && p.inherited_fields.includes("address"))
    ? <p className="text-xs text-gray-500 truncate">{p.address}</p>
    : null;

  return (
    /* Session 21: the card USED to be one big <Link>, which is exactly why the
       guest rows could not be links themselves — an <a> must not nest inside an
       <a>, and React quietly renders the invalid markup that results. Clicking a
       guest name therefore landed on the property's Master Data (the operator’s find).
       The fix is structural: the card is a plain container, and the two things
       worth clicking say so on their own. */
    <div
      className={cx(
        "bg-card border border-border rounded-xl p-4 hover:border-border-strong transition-colors grid grid-cols-1 gap-2 content-start",
        isUnit ? "md:row-span-2 md:grid-rows-subgrid" : CARD_BANDS,
      )}
    >
      {/* Band 1 (standalone) or 2 (unit): who this is. A unit's address and its
          inactive badge ride in here too, because a unit has no band of its own
          below the guests. */}
      <div className="min-w-0">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <Link
              to={`/rentals/${p.id}`}
              className="text-lg font-semibold text-gray-900 truncate block hover:text-accent-500 transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 rounded"
            >
              {p.name}
            </Link>
            <p className="text-sm text-gray-400 truncate">{facts.length > 0 ? facts.join(" · ") : "—"}</p>
          </div>
          <div className="flex items-center gap-2 flex-shrink-0">
            {isUnit && !p.is_active && <Badge tone="neutral">Inactive</Badge>}
            <TenantBadge tenantId={p.tenant_id} short className="flex-shrink-0" />
          </div>
        </div>
        {isUnit && address}
      </div>
      {/* Band 2 of a standalone rental. Kept as an element even when empty,
          or the guests would slide up into the band a building's unit names
          occupy, which is the misalignment this layout exists to end. Hidden
          below md, where it would only add a gap. */}
      {!isUnit && (address ?? <div aria-hidden className="max-md:hidden" />)}

      {/* Upcoming guests, right in the tile (the operator 2026-07-27), each row now a
          link straight to its booking (the operator 2026-07-31). Level with the
          neighbours through the shared band, not a reserved height. */}
      <div className="min-w-0">
        <Eyebrow className="mb-1.5">Upcoming guests</Eyebrow>
        {shown.length === 0 ? (
          <p className="text-sm text-gray-400">No upcoming bookings.</p>
        ) : (
          <div className="divide-y divide-border">
            {shown.map((b) => {
              const inHouse = b.check_in <= todayIso && b.check_out > todayIso;
              // `flex-wrap` below is load-bearing since 14-D. The date range is
              // `whitespace-nowrap` and needs 210px at the 125% text scale,
              // which is more than this tile has at 1024px wide: without a wrap
              // the guest name was squeezed to literally 0px AND the row still
              // overflowed its card. Wrapping costs nothing where there is room
              // (the row stays on one line at 1440, and at 100%) and drops the
              // dates to a second line only when the alternative would be
              // losing the name.
              return (
                <Link
                  key={b.id}
                  to={`/rentals/bookings/${b.id}`}
                  className={cx(
                    "flex flex-wrap items-center gap-2 py-1.5 min-w-0 -mx-1 px-1 rounded hover:bg-card-raised transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                    // 40px, four short of the floor, in a stack of rows a
                    // couple of pixels apart — the classic "opened the wrong
                    // booking" geometry.
                    TOUCH_TARGET,
                  )}
                >
                  {/* A FLOOR, not `min-w-0` (Durchspiel 2026-08-15). `flex-wrap`
                      alone does not save the name: a flex item that may shrink
                      to zero never forces a wrap, it just disappears — measured
                      at 3px wide while the badge, the dates and the nights all
                      fitted on one line. 14-D fixed the same symptom by adding
                      the wrap, and the wrap only bites once this item refuses
                      to get smaller. Widening the card by 8px in this round was
                      enough to tip it back, which is the tell that the wrap was
                      never the real guard. */}
                  <span className="flex-1 min-w-24 truncate text-sm text-gray-800">
                    {b.guest_name || b.ical_summary || "(no guest name)"}
                  </span>
                  {inHouse && <Badge tone="success" className="flex-shrink-0">In house</Badge>}
                  <span className="ml-auto text-xs text-gray-500 tabular-nums whitespace-nowrap">
                    {formatDate(b.check_in)} → {formatDate(b.check_out)}
                  </span>
                  <span className="text-xs text-gray-400 tabular-nums whitespace-nowrap flex-shrink-0">
                    {b.nights}n{b.guests_count != null && <> · {b.guests_count}p</>}
                  </span>
                </Link>
              );
            })}
            {more > 0 && (
              <Link
                to={`/rentals/${p.id}?tab=bookings`}
                className={cx("flex items-center text-xs text-gray-400 hover:text-accent-500 md:pt-1.5 transition-colors", TOUCH_TARGET)}
              >
                + {more} more
              </Link>
            )}
          </div>
        )}
      </div>

      {/* Band 4. A unit whose building is filtered out of THIS list (search,
          or "hide inactive" on the building) lands here as standalone rather
          than vanishing, but it still must not claim a ROI of its own. */}
      {!isUnit && (p.parent_id !== null ? (
        <div className="flex items-center gap-3 text-xs pt-2 border-t border-border">
          <span className="text-gray-400">Finances are kept per building</span>
          {!p.is_active && <Badge tone="neutral" className="ml-auto">Inactive</Badge>}
        </div>
      ) : (
        <RoiLine roi={roi} tenantId={p.tenant_id} inactive={!p.is_active} />
      ))}
    </div>
  );
}

/** A building with its units (Session RS, A.7).
 *
 *  The header carries what belongs to the BUILDING — address, company badge and
 *  the ROI of the whole subtree — and the units sit inside it. A building is
 *  never booked, so it has no guest list of its own; what it has is the money,
 *  which is exactly the split the tree is for. */
function BuildingGroup({ building, units, roi, staysByProperty }: {
  building: Property;
  units: Property[];
  roi?: PropertyRoi;
  staysByProperty: Map<number, Booking[]>;
}) {
  const inline = Math.min(units.length, MAX_INLINE_UNITS);
  return (
    /* The section is a GRID ITEM in the page's card grid, spanning as many
       columns as it has units (Durchspiel 2026-08-15). As its own full-width
       block it forced every standalone rental onto a row of its own — "sie
       rutschen untereinander, und da muss man dann scrollen" — while at 1920px
       there is room for five cards side by side. */
    <section
      className={cx(
        "rounded-xl border border-border bg-surface p-3 grid grid-cols-1 gap-2 content-start",
        CARD_BANDS,
        SPAN_BY_UNITS[inline],
      )}
    >
      <div className="flex items-start justify-between gap-2 flex-wrap">
        <div className="min-w-0">
          <Link
            to={`/rentals/${building.id}`}
            className="text-lg font-semibold text-gray-900 truncate block hover:text-accent-500 transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 rounded"
          >
            {building.name}
          </Link>
          {/* Kind and address on ONE line: two stacked lines cost 20px in a
              header that is already only a label for the cards below it. */}
          <p className="text-sm text-gray-400 truncate">
            Building · {units.length} unit{units.length !== 1 ? "s" : ""}
            {building.address && <span className="text-gray-500"> · {building.address}</span>}
          </p>
        </div>
        <TenantBadge tenantId={building.tenant_id} short className="flex-shrink-0" />
      </div>

      {/* Bands 2 and 3: the units lay their name and their guests onto the
          section's bands, so a unit's guest list starts on the same line as a
          standalone rental's next to it. The row gap matches the section's
          (gap-2) so the two bands stay one band apart in both. */}
      <div className={cx("grid grid-cols-1 gap-3 md:gap-y-2 md:row-span-2 md:grid-rows-subgrid", UNIT_COLS[inline])}>
        {units.map((u) => (
          <PropertyCard key={u.id} p={u} stays={staysByProperty.get(u.id) ?? []} variant="unit" />
        ))}
      </div>

      {/* Band 4: the money of the whole building, at the foot like every
          standalone rental's. Its units carry none (Session RS, A.4). */}
      <RoiLine roi={roi} tenantId={building.tenant_id} inactive={!building.is_active} />
    </section>
  );
}

export default function RentalsPage() {
  const isMobile = useIsMobile();
  const [params, setParams] = useSearchParams();
  const search = params.get("search") ?? "";
  const showInactive = params.get("inactive") === "1";

  function setParam(key: string, value: string | null) {
    setParams((p) => { if (value) p.set(key, value); else p.delete(key); return p; });
  }

  const activeFilterCount = (search ? 1 : 0) + (showInactive ? 1 : 0);

  const { data: properties = [], isLoading, isError } = useQuery<Property[]>({
    queryKey: ["properties", search, showInactive],
    queryFn: () =>
      api.get("/properties", {
        params: {
          search: search || undefined,
          is_active: showInactive ? undefined : true,
        },
      }).then((r) => r.data),
  });

  // Portfolio ROI across ALL properties (inactive history included — backend
  // semantics); per-card lines come from the same response.
  const { data: summary } = useQuery<RoiSummary>({
    queryKey: ["properties-roi-summary"],
    queryFn: () => api.get("/properties/roi/summary").then((r) => r.data),
  });
  const roiById = new Map((summary?.items ?? []).map((i) => [i.property_id, i]));
  // NI-4: the portfolio sums every visible property. One currency among
  // their companies can be named; several cannot be added up honestly.
  const currencyOf = useTenantCurrency();
  const portfolioCurrencies = new Set(properties.map((p) => currencyOf(p.tenant_id)));
  const portfolioCurrency: string | null = portfolioCurrencies.size > 1
    ? null
    : ([...portfolioCurrencies][0] ?? instanceCurrency());

  // One bookings fetch feeds every tile's guest list — same query the
  // dashboard widget uses, so the cache is shared.
  const todayIso = new Date().toISOString().slice(0, 10);
  const { data: bookings = [] } = useQuery<Booking[]>({
    queryKey: ["dashboard-bookings"],
    queryFn: () => api.get("/bookings", {
      params: { date_from: todayIso, status: "confirmed" },
    }).then((r) => r.data),
    refetchInterval: 60_000,
  });
  const staysByProperty = new Map<number, Booking[]>();
  for (const b of [...bookings].sort((a, z) => a.check_in.localeCompare(z.check_in))) {
    const list = staysByProperty.get(b.property_id) ?? [];
    list.push(b);
    staysByProperty.set(b.property_id, list);
  }

  // The building/unit split, derived from the list itself (Session RS).
  // `visible` is what the filters left over, so a unit whose building was
  // filtered away has no group to sit in and falls into `loose`.
  const visible = new Set(properties.map((p) => p.id));
  const unitsByParent = new Map<number, Property[]>();
  for (const p of properties) {
    if (p.parent_id === null || !visible.has(p.parent_id)) continue;
    const list = unitsByParent.get(p.parent_id) ?? [];
    list.push(p);
    unitsByParent.set(p.parent_id, list);
  }
  const buildings = properties.filter((p) => (unitsByParent.get(p.id)?.length ?? 0) > 0);
  const loose = properties.filter(
    (p) => (unitsByParent.get(p.id)?.length ?? 0) === 0
      && (p.parent_id === null || !visible.has(p.parent_id)),
  );

  // Column COUNT from a rem measure, not from a px breakpoint (14-D).
  // Tailwind's `sm:`/`xl:` are media queries, and a media query cannot see the
  // text scale — at 150% the four columns still applied at 1024px and each one
  // was too narrow for its own label. `auto-fit` + `minmax` in rem asks the only
  // question that matters ("does a column still fit?") and re-answers it at
  // every scale. This is the pattern to copy wherever a fixed column count meets
  // scalable type.
  const portfolio = summary ? (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(min(9rem,100%),1fr))] gap-3">
      <PortfolioTile label="Invested" value={portfolioCurrency ? formatWithSign(summary.totals.total_investment, portfolioCurrency) ?? "—" : "Mixed currencies"} />
      <PortfolioTile label="Net result" value={portfolioCurrency ? formatWithSign(summary.totals.net_result, portfolioCurrency) ?? "—" : "Mixed currencies"} />
      <PortfolioTile label="ROI" value={formatPct(summary.totals.roi_pct)} accent />
      <PortfolioTile label="Annualized" value={formatPct(summary.totals.annualized_roi_pct)} />
    </div>
  ) : null;

  return (
    <RentalsShell
      actions={
        <>
          {/* HK-1: the Monday sheet, printed and pinned up. CAL-DENSE-1:
              the month plan, one row per unit. */}
          <Link to="/print/rentals-week" className={buttonClass("secondary")}>
            Week sheet
          </Link>
          <Link to="/print/rentals-month" className={buttonClass("secondary")}>
            Month sheet
          </Link>
          <Link to="/rentals/new">
            <Button icon="plus" variant="primary">New property</Button>
          </Link>
        </>
      }
    >
      <div className={cx("space-y-4", TOOLBAR_CLEARANCE)}>
        {/* Filters (in URL — browser-back returns to the filtered list) */}
        <StickyToolbar>
          {/* Contiguous case: every control here narrows the list, and
              "+ New property" lives in the PageHeader, so one wrapper does it
              and above md nothing changes at all (D160). */}
          <FilterSheet activeCount={activeFilterCount}>
          <div className="flex items-center gap-3 flex-wrap max-md:flex-col max-md:items-stretch">
            <Input
              type="search"
              dense
              fluid
              className="w-64"
              placeholder="Search name…"
              value={search}
              onChange={(e) => setParam("search", e.target.value || null)}
            />
            <label className="flex items-center gap-1.5 text-xs text-gray-500 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={showInactive}
                onChange={(e) => setParam("inactive", e.target.checked ? "1" : null)}
              />
              Show inactive
            </label>
            {!isLoading && !isError && (
              <span className="text-xs text-gray-400 ml-auto max-md:ml-0 tabular-nums">
                {properties.length} propert{properties.length !== 1 ? "ies" : "y"}
              </span>
            )}
          </div>
          </FilterSheet>
        </StickyToolbar>

        {/* D161: the four portfolio tiles render BELOW the list on a phone —
            same two-branch shape as the staff payroll card, and for the same
            reason. `portfolio` is defined once and rendered in exactly one of
            the two positions, so there is no duplicate DOM and no pair of
            display utilities racing each other. */}
        {!isMobile && portfolio}

        {isLoading ? (
          <SkeletonList
            rows={3}
            variant="card"
            columns="grid-cols-[repeat(auto-fit,minmax(min(20rem,100%),1fr))]"
            cardClassName="h-64 p-5"
          />
        ) : isError ? (
          <EmptyState title="Could not load properties" hint="Check your connection and try reloading." />
        ) : properties.length === 0 ? (
          <EmptyState
            title={search ? "No properties match this search." : "No properties yet."}
            action={
              !search ? (
                <Link to="/rentals/new">
                  <Button variant="primary">Add the first property</Button>
                </Link>
              ) : undefined
            }
          />
        ) : (
          /* Three across at full width (the operator 2026-07-27) — with three rentals
             that is one full row of big tiles, not five slim columns.

             `min(20rem,100%)` rather than a bare `20rem` (23-D, the operator’s phone
             test): a `minmax` MINIMUM never shrinks, so a 320px track inside a
             288px content area made the whole page scroll sideways. 23-B found
             and fixed exactly this on Settings and documented it in
             ProfilePage.tsx; these two grids were missed. The number stays what
             it was — it just stops lying about widths below its own. */
          /* Session RS: grouped by building. Buildings come first as full-width
             sections (their unit grid needs the width), then everything
             standalone shares ONE grid — which keeps the "three across" tiles
             the operator asked for in 14-C, and is the only shape the screen has
             today, since every property is currently a root without units.
             Grouping reads `parent_id` off the SAME list response: no second
             request, no per-row lookup. */
          /* `items-start` only below md: from md up every item must stretch
             over its four bands, or the finance footers stop being level. */
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(20rem,100%),1fr))] gap-3 max-md:items-start">
            {buildings.map((root) => (
              <BuildingGroup
                key={root.id}
                building={root}
                units={unitsByParent.get(root.id) ?? []}
                roi={roiById.get(root.id)}
                staysByProperty={staysByProperty}
              />
            ))}
            {loose.map((p) => (
              <PropertyCard
                key={p.id}
                p={p}
                roi={roiById.get(p.id)}
                stays={staysByProperty.get(p.id) ?? []}
                variant="standalone"
              />
            ))}
          </div>
        )}

        {isMobile && portfolio}
      </div>
    </RentalsShell>
  );
}
