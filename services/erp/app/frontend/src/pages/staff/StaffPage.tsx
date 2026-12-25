import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Employee } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { StaffShell } from "@/components/staff/StaffNav";
import { useActiveCompany } from "@/lib/jurisdiction";
import { formatWithSign } from "@/lib/regional";
import PayrollCard from "@/components/staff/PayrollCard";
import { EmploymentTypeBadge, InactiveBadge } from "@/components/staff/StaffBadges";
import {
  Button,
  Card,
  EmptyState,
  Eyebrow,
  FilterSheet,
  Input,
  Segmented,
  Select,
  StickyToolbar,
  TOOLBAR_CLEARANCE,
  Td,
  SkeletonList,
  Th,
  cx,
} from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";
import {
  EMPLOYMENT_TYPES, EMPLOYMENT_TYPE_LABELS, fetchBlob, formatDate,
} from "@/lib/staffFormat";

type SortKey = "name" | "position" | "type" | "hired";

function EmployeeCard({ e }: { e: Employee }) {
  const initials = `${e.first_name[0] ?? "?"}${e.last_name[0] ?? "?"}`.toUpperCase();
  return (
    <Link
      to={`/staff/${e.id}`}
      className="bg-card border border-border rounded-xl p-4 hover:border-border-strong transition-colors flex flex-col gap-2"
    >
      <div className="flex items-start gap-3">
        <div className="w-9 h-9 rounded-full bg-accent-100 text-accent-700 flex items-center justify-center text-xs font-semibold flex-shrink-0">
          {initials}
        </div>
        <div className="min-w-0">
          <p className="text-sm font-semibold text-gray-900 truncate">
            {e.first_name} {e.last_name}
          </p>
          <p className="text-sm text-gray-500 truncate">
            {e.position ?? EMPLOYMENT_TYPE_LABELS[e.employment_type]}
          </p>
        </div>
      </div>
      <div className="flex flex-wrap gap-1 items-center">
        <EmploymentTypeBadge type={e.employment_type} />
        {!e.is_active && <InactiveBadge />}
        {e.hire_date && (
          <span className="text-xs text-gray-400 ml-auto">since {formatDate(e.hire_date)}</span>
        )}
      </div>
    </Link>
  );
}

function money(amount: string | null, currency: string): string | null {
  return formatWithSign(amount, currency);
}

function EmployeeTable({ employees, sort, onSort }: {
  employees: Employee[]; sort: { key: SortKey; dir: 1 | -1 }; onSort: (k: SortKey) => void;
}) {
  const currency = useActiveCompany().currency;
  const cols: { key: SortKey; label: string }[] = [
    { key: "name", label: "Name" },
    { key: "position", label: "Position" },
    { key: "type", label: "Type" },
    { key: "hired", label: "Hired" },
  ];
  return (
    <Card>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr>
              {cols.map((c) => (
                <Th key={c.key}>
                  <button
                    onClick={() => onSort(c.key)}
                    className="font-medium hover:text-gray-900 transition-colors"
                  >
                    {c.label}{sort.key === c.key ? (sort.dir === 1 ? " ↑" : " ↓") : ""}
                  </button>
                </Th>
              ))}
              <Th>Compensation</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {employees.map((e) => (
              <tr key={e.id} className={"hover:bg-card-raised transition-colors"}>
                <Td>
                  <Link to={`/staff/${e.id}`} className="font-medium text-accent-500 hover:underline">
                    {e.last_name}, {e.first_name}
                  </Link>
                  {!e.is_active && <span className="ml-2"><InactiveBadge /></span>}
                </Td>
                <Td>{e.position ?? "—"}</Td>
                <Td><EmploymentTypeBadge type={e.employment_type} /></Td>
                <Td className="tabular-nums">{formatDate(e.hire_date)}</Td>
                <Td className="tabular-nums">
                  {money(e.salary_amount, currency) ?? (e.daily_rate ? `${money(e.daily_rate, currency)}/day` : e.hourly_rate ? `${money(e.hourly_rate, currency)}/h` : "—")}
                </Td>
                <Td className="text-right">
                  <Link to={`/staff/${e.id}`} className="text-xs text-accent-500 hover:underline">Open</Link>
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export default function StaffPage() {
  const { can } = useAuth();
  const toast = useToast();
  const isMobile = useIsMobile();
  const [params, setParams] = useSearchParams();
  const search = params.get("search") ?? "";
  const employmentType = params.get("type") ?? "";
  const showInactive = params.get("inactive") === "1";
  const view = params.get("view") === "table" ? "table" : "cards";
  const sortKey = (params.get("sort") as SortKey) ?? "name";
  const sortDir: 1 | -1 = params.get("dir") === "desc" ? -1 : 1;

  function setParam(key: string, value: string | null) {
    setParams((p) => { if (value) p.set(key, value); else p.delete(key); return p; });
  }

  // Only what NARROWS the list counts. The card/table choice and the export sit
  // in the same sheet but change nothing about which employees are shown, and a
  // badge that counts them would say "filtered" about an unfiltered list.
  const activeFilterCount =
    (search ? 1 : 0) + (employmentType ? 1 : 0) + (showInactive ? 1 : 0);

  const { data: employees = [], isLoading, isError } = useQuery<Employee[]>({
    queryKey: ["employees", search, employmentType, showInactive],
    queryFn: () =>
      api.get("/staff/employees", {
        params: {
          search: search || undefined,
          employment_type: employmentType || undefined,
          // Default view: active staff only; the toggle includes inactive too.
          is_active: showInactive ? undefined : true,
        },
      }).then((r) => r.data),
  });

  const sorted = [...employees].sort((a, b) => {
    const cmp = (() => {
      switch (sortKey) {
        case "position": return (a.position ?? "").localeCompare(b.position ?? "");
        case "type": return a.employment_type.localeCompare(b.employment_type);
        case "hired": return (a.hire_date ?? "").localeCompare(b.hire_date ?? "");
        default: return `${a.last_name} ${a.first_name}`.localeCompare(`${b.last_name} ${b.first_name}`);
      }
    })();
    return cmp * sortDir;
  });

  function onSort(key: SortKey) {
    if (sortKey === key) setParam("dir", sortDir === 1 ? "desc" : null);
    else { setParam("sort", key === "name" ? null : key); setParam("dir", null); }
  }

  // NI-4: the SARS export exists only where the company's jurisdiction
  // registers employees with SARS; the server refuses it everywhere else.
  const taxRegistrations = useActiveCompany().jurisdiction?.tax_registrations ?? false;

  async function exportSars() {
    const year = new Date().getFullYear();
    try {
      await fetchBlob(`/staff/export/sars?year=${year}`, { filename: `sars-staff-export-${year}.csv` });
      toast("SARS export downloaded.");
    } catch {
      toast("Could not download the SARS export.", "error");
    }
  }

  return (
    <StaffShell
      actions={
        <>
          {/* D160: a once-a-year tax export is exactly what belongs behind the
              fold on a phone, so below md it moves into the sheet and only the
              primary action stays in the header. The active-company switcher
              stays visible either way — it is in `StaffNav`, and on a
              tenant-bound module knowing which company you are looking at is
              not a filter, it is the context of everything on the screen. */}
          {!isMobile && taxRegistrations && <Button onClick={exportSars}>SARS export (CSV)</Button>}
          {can("staff", "manage") && (
            <Link to="/staff/new">
              <Button variant="primary">+ New employee</Button>
            </Link>
          )}
        </>
      }
    >
      <div className={cx("space-y-4", TOOLBAR_CLEARANCE)}>
        {/* Filters (all in URL — browser-back returns to the filtered list) */}
        <StickyToolbar>
          {/* Contiguous case, like Contacts: one wrapper, and above md
              `FilterSheet` renders its children and nothing else, so the
              desktop row below is untouched. The `max-md:` utilities only
              exist inside the sheet, where a 343px-wide flex row would
              otherwise wrap into a ragged three lines. */}
          <FilterSheet activeCount={activeFilterCount}>
          <div className="flex items-center gap-3 flex-wrap max-md:flex-col max-md:items-stretch">
            <Input
              type="search"
              dense
              fluid
              className="w-64"
              placeholder="Search name, email, position…"
              value={search}
              onChange={(e) => setParam("search", e.target.value || null)}
            />
            <Select
              dense
              value={employmentType}
              onChange={(e) => setParam("type", e.target.value || null)}
            >
              <option value="">All types</option>
              {EMPLOYMENT_TYPES.map((t) => (
                <option key={t} value={t}>{EMPLOYMENT_TYPE_LABELS[t]}</option>
              ))}
            </Select>
            <label className="flex items-center gap-1.5 text-xs text-gray-500 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={showInactive}
                onChange={(e) => setParam("inactive", e.target.checked ? "1" : null)}
              />
              Show inactive
            </label>
            <div className="ml-auto flex items-center gap-3 max-md:ml-0 max-md:justify-between">
              {!isLoading && !isError && (
                <span className="text-xs text-gray-400 tabular-nums">
                  {sorted.length} result{sorted.length !== 1 ? "s" : ""}
                </span>
              )}
              <Segmented
                value={view}
                options={[
                  { value: "cards", label: "Cards" },
                  { value: "table", label: "Table" },
                ]}
                onChange={(v) => setParam("view", v === "cards" ? null : v)}
                size="sm"
                ariaLabel="List layout"
              />
            </div>
          </div>
          {isMobile && taxRegistrations && (
            <div className="border-t border-border pt-4 space-y-2">
              <Eyebrow>Export</Eyebrow>
              <Button className="w-full" onClick={exportSars}>
                SARS export (CSV)
              </Button>
            </div>
          )}
          </FilterSheet>
        </StickyToolbar>

        {/* Moved here from Finance on 2026-07-26: this figure always answers
            for the active company, which contradicted Finance's own company
            selector sitting right above it.

            D161: below md it renders AFTER the list instead. A summary is what
            you look up second; on a phone it was the whole first screen and the
            first employee started below the fold. The two branches are mutually
            exclusive, so this is one instance either way — deliberately not
            `hidden md:block` on two copies, which would mount the query twice
            and let Tailwind's output order decide which display utility wins. */}
        {!isMobile && <PayrollCard />}

        {isLoading ? (
          <SkeletonList
            rows={6}
            variant="card"
            columns="grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5"
            cardClassName="h-24"
          />
        ) : isError ? (
          <EmptyState title="Could not load employees" hint="Check your connection and try reloading." />
        ) : sorted.length === 0 ? (
          <EmptyState
            title={search || employmentType ? "No employees match these filters." : "No employees yet."}
            action={
              !search && !employmentType && can("staff", "manage") ? (
                <Link to="/staff/new">
                  <Button variant="primary">Add the first employee</Button>
                </Link>
              ) : undefined
            }
          />
        ) : view === "table" ? (
          <EmployeeTable employees={sorted} sort={{ key: sortKey, dir: sortDir }} onSort={onSort} />
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-3">
            {sorted.map((e) => <EmployeeCard key={e.id} e={e} />)}
          </div>
        )}

        {isMobile && <PayrollCard />}
      </div>
    </StaffShell>
  );
}
