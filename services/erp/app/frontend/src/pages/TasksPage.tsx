import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import TaskForm from "@/components/tasks/TaskForm";
import TaskCard from "@/components/tasks/TaskCard";
import { useTaskActions } from "@/components/tasks/useTaskActions";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import { Button, FilterSheet, ScrollArea, Segmented, cx } from "@/components/ui";
import { emptyTaskForm, type TaskFormState } from "@/lib/taskFormat";
import type { Task } from "@/lib/types";

type StatusFilter = "open" | "completed" | "all";
type DueFilter = "overdue" | "soon" | null;

interface CockpitCounters {
  tasks_due_soon: { id: number }[];
  tasks_overdue: { id: number }[];
  open_tasks_total: number;
}

const DUE_SOON_DAYS = 14;

const STATUS_TABS: { value: StatusFilter; label: string }[] = [
  { value: "open", label: "Open" },
  { value: "completed", label: "Completed" },
  { value: "all", label: "All" },
];

function dueFilterLabel(due: DueFilter): string {
  return due === "overdue" ? "Overdue only" : "Due soon only";
}

/** The three counters, moved INTO this widget on 2026-07-26. They used to be a
 *  separate full-width row of tiles whose only job was to filter this list;
 *  the operator’s verdict was that the value did not justify the space, and that
 *  everything task-shaped belongs in one place. Same click behaviour as before,
 *  a fraction of the height, and the count now sits next to what it counts. */
function CounterChip({
  label, value, tone, active, onClick,
}: {
  label: string;
  value: number | undefined;
  tone: string;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cx(
        // Centred and a size up from the surrounding controls (the operator
        // 2026-07-27): these three are the widget's headline numbers, not just
        // another filter row.
        "flex items-baseline gap-2 rounded-full border px-4 h-9 transition-colors",
        "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
        active
          ? "border-accent-500 bg-accent-50"
          : "border-border bg-card-raised hover:border-border-strong",
      )}
    >
      <span className={cx("text-lg font-semibold tabular-nums", tone)}>{value ?? "–"}</span>
      <span className="text-sm text-gray-500 whitespace-nowrap">{label}</span>
    </button>
  );
}

// Tasks are cross-tenant (decision 2026-07-14): the list shows both companies.
// No tenant filter here — a user's task volume is small enough that filtering
// adds little (the operator 2026-07-14). tenant_id stays a per-task badge, still
// choosable at create time for the rare company-specific task.
//
// This is a dashboard widget, not a route (there is no /tasks path). 14-B made
// it look like one: it lost its own page title and its 48rem cap, which made a
// full-width tile render a narrow column of tasks with empty space beside it.
// The card count is the widget's width, the list scrolls inside the card so
// the filters and the "New task" button stay put (D60).
export default function TasksPage({ span = 2 }: { span?: 1 | 2 }) {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") as StatusFilter) ?? "open";
  const mineOnly = params.get("mine") === "true";
  const dueFilter = ((): DueFilter => {
    const d = params.get("due");
    return d === "overdue" || d === "soon" ? d : null;
  })();

  const [creating, setCreating] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { saving, create, save, toggleComplete, remove } = useTaskActions(setError);

  function setStatus(s: StatusFilter) {
    setParams((p) => { p.set("status", s); return p; });
  }
  function setMineOnly(v: boolean) {
    setParams((p) => { if (v) p.set("mine", "true"); else p.delete("mine"); return p; });
  }
  function clearDueFilter() {
    setParams((p) => { p.delete("due"); return p; });
  }
  function setDue(due: DueFilter, nextStatus: StatusFilter) {
    setParams((p) => {
      p.set("status", nextStatus);
      if (due) p.set("due", due); else p.delete("due");
      return p;
    });
  }

  // Same query key as the old counter widget, so both read one cached response.
  const { data: counters } = useQuery<CockpitCounters>({
    queryKey: ["cockpit"],
    queryFn: () => api.get("/cockpit").then((r) => r.data),
    refetchInterval: 60_000,
  });

  // Follow-ups are real tasks since Session 10 (crm_note_id marks them) —
  // they arrive in this one due-date-sorted feed, no separate section anymore.
  const { data: tasks = [], isLoading } = useQuery<Task[]>({
    queryKey: ["tasks", mineOnly],
    queryFn: () => api.get("/tasks", {
      params: { owner_me: mineOnly || undefined },
    }).then((r) => r.data),
  });

  const now = Date.now();
  const soonCutoff = now + DUE_SOON_DAYS * 24 * 60 * 60 * 1000;
  // What a closed sheet must not be able to hide: a status other than the
  // default "open", the "only mine" narrowing, and a due filter. The due filter
  // is also visible as an active counter chip above the sheet, which is why it
  // is counted rather than relied upon.
  const filterCount = (status !== "open" ? 1 : 0) + (mineOnly ? 1 : 0) + (dueFilter ? 1 : 0);

  const filtered = tasks.filter((t) => {
    if (status === "open" && t.completed_at) return false;
    if (status === "completed" && !t.completed_at) return false;
    if (dueFilter) {
      if (!t.due_date) return false;
      const due = new Date(t.due_date).getTime();
      if (dueFilter === "overdue" && !(due < now && !t.completed_at)) return false;
      if (dueFilter === "soon" && !(due >= now && due <= soonCutoff)) return false;
    }
    return true;
  });

  async function createTask(f: TaskFormState) {
    if (await create(f)) setCreating(false);
  }
  async function saveEdit(id: number, f: TaskFormState) {
    if (await save(id, f)) setEditingId(null);
  }

  // `grid-cols-1` is not redundant with the implicit single column: without it
  // the base track is `auto`, which is min-content bound, so a long task title
  // pushed the whole grid to 356px inside a 283px card at 375. Tailwind's
  // `grid-cols-1` compiles to `minmax(0, 1fr)`, which is the part that lets a
  // track shrink below its content and hand the truncation back to the cell.
  const columns = span === 2 ? "grid-cols-1 sm:grid-cols-2 xl:grid-cols-3" : "grid-cols-1";

  // The list scrolls inside the card. Its `px-1` keeps the focus ring of an
  // edge card clear of the scroll container's clipping edge; a negative margin
  // there would push the widget 4px past its own card instead.

  return (
    <div id="task-manager" className="scroll-mt-4 h-full">
      <WidgetCard
        title="Tasks"
        actions={
          !creating && (
            <Button variant="primary" size="sm" onClick={() => setCreating(true)}>
              + New task
            </Button>
          )
        }
      >
        <div className="space-y-3">
          <div className="flex items-center justify-center gap-3 flex-wrap">
            <CounterChip
              label="open"
              value={counters?.open_tasks_total}
              tone="text-gray-900"
              active={status === "open" && dueFilter === null}
              onClick={() => setDue(null, "open")}
            />
            <CounterChip
              label="due soon"
              value={counters?.tasks_due_soon.length}
              tone="text-accent-500"
              active={dueFilter === "soon"}
              onClick={() => setDue("soon", "open")}
            />
            <CounterChip
              label="overdue"
              value={counters?.tasks_overdue.length}
              tone="text-red-500"
              active={dueFilter === "overdue"}
              onClick={() => setDue("overdue", "open")}
            />
          </div>

          {/* MOB-1, Zug 2: this row goes behind one tap below `md`.
              The counter chips above it do NOT — they are counters first and a
              filter second, and hiding a number is not the same as hiding a
              control.

              This widget is the task list: the brief lists `/tasks` as a page
              to fix, and there is no such route — `TasksPage` is a dashboard
              widget (`components/dashboard/registry.tsx`), so the list is
              measured on `/`. The row is therefore not page chrome and does not
              move `chromeShare`; it is one 44px band inside the card, which on
              a phone is a third of what the widget shows. */}
          <FilterSheet title="Task filters" activeCount={filterCount}>
            <div className="flex items-center gap-3 flex-wrap max-md:flex-col max-md:items-stretch">
              <Segmented
                value={status}
                options={STATUS_TABS}
                onChange={setStatus}
                size="sm"
                ariaLabel="Filter tasks by status"
              />
              <label className="flex items-center gap-1.5 text-sm text-gray-500 cursor-pointer">
                <input type="checkbox" checked={mineOnly} onChange={(e) => setMineOnly(e.target.checked)} />
                Only my tasks
              </label>
              {dueFilter && (
                <button
                  onClick={clearDueFilter}
                  className="text-xs text-accent-700 bg-accent-50 border border-accent-200 rounded-full px-2.5 py-1 hover:bg-accent-100"
                >
                  {dueFilterLabel(dueFilter)} ✕
                </button>
              )}
              {!isLoading && (
                <span className="text-xs text-gray-400 md:ml-auto tabular-nums">
                  {filtered.length} task{filtered.length !== 1 ? "s" : ""}
                </span>
              )}
            </div>
          </FilterSheet>

          {error && <p className="text-sm text-red-600 bg-red-50 rounded-lg px-3 py-2">{error}</p>}

          {creating && (
            <TaskForm
              initial={emptyTaskForm(user?.default_tenant_id ?? null, null, user?.id ?? null)}
              onSave={createTask}
              onCancel={() => setCreating(false)}
              saving={saving}
            />
          )}

          {isLoading ? (
            <WidgetNote>Loading…</WidgetNote>
          ) : filtered.length === 0 ? (
            <WidgetNote>
              {status === "open" ? "No open tasks. All caught up." : "No tasks here."}
            </WidgetNote>
          ) : (
            <ScrollArea max="xl" className="px-1">
              <div className={`grid ${columns} gap-3 items-stretch`}>
                {filtered.map((t) => (
                  <TaskCard
                    key={t.id}
                    task={t}
                    editing={editingId === t.id}
                    canEdit={t.owner_user_id === user?.id || user?.role === "admin"}
                    onEdit={() => setEditingId(t.id)}
                    onCancelEdit={() => setEditingId(null)}
                    onSave={(f) => saveEdit(t.id, f)}
                    onToggleComplete={() => toggleComplete(t)}
                    onDelete={() => remove(t.id)}
                    saving={saving}
                  />
                ))}
              </div>
            </ScrollArea>
          )}
        </div>
      </WidgetCard>
    </div>
  );
}
