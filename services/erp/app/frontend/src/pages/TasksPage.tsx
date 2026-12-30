import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import TaskDialog from "@/components/tasks/TaskDialog";
import TaskRow from "@/components/tasks/TaskRow";
import { useTaskActions } from "@/components/tasks/useTaskActions";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import { Button, QuietSelect, RowList, Segmented } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";
import { parseApi } from "@/lib/datetime";
import type { Task } from "@/lib/types";

type StatusFilter = "open" | "completed" | "all";
type DueFilter = "overdue" | "soon" | null;

interface CockpitCounters {
  tasks_due_soon: { id: number }[];
  tasks_overdue: { id: number }[];
  open_tasks_total: number;
}

const DUE_SOON_DAYS = 14;

/** One row of views, each with its number where it has one. They were three
 *  counter chips, a status switch, a due filter and "All" until MOB-MAIL, in
 *  three rows that could contradict each other ("Completed" and "Overdue"). */
type TaskView = "open" | "soon" | "overdue" | "completed" | "all";

/** How many a phone shows before it asks. A list that scrolls inside a page
 *  that scrolls catches the thumb, so there it is short instead. */
const ON_A_PHONE = 6;

// Tasks are cross-tenant (decision 2026-07-14): the list shows both companies.
// No tenant filter here — a user's task volume is small enough that filtering
// adds little (the operator 2026-07-14). tenant_id stays a per-task badge, still
// choosable at create time for the rare company-specific task.
//
// This is a dashboard widget, not a route (there is no /tasks path). 14-B made
// it look like one: it lost its own page title and its 48rem cap, which made a
// full-width tile render a narrow column of tasks with empty space beside it.
// The list scrolls inside the card so the views and "New task" stay put (D60).
export default function TasksPage() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") as StatusFilter) ?? "open";
  const mineOnly = params.get("mine") === "true";
  const dueFilter = ((): DueFilter => {
    const d = params.get("due");
    return d === "overdue" || d === "soon" ? d : null;
  })();

  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<Task | null>(null);
  const [everything, setEverything] = useState(false);
  const isMobile = useIsMobile();
  const { toggleComplete, remove } = useTaskActions();

  const view: TaskView = dueFilter ?? status;
  function setView(next: TaskView) {
    setParams((p) => {
      const due = next === "soon" || next === "overdue";
      p.set("status", due ? "open" : next);
      if (due) p.set("due", next); else p.delete("due");
      return p;
    });
  }
  function setMineOnly(v: boolean) {
    setParams((p) => { if (v) p.set("mine", "true"); else p.delete("mine"); return p; });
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
  const filtered = tasks.filter((t) => {
    if (status === "open" && t.completed_at) return false;
    if (status === "completed" && !t.completed_at) return false;
    if (dueFilter) {
      if (!t.due_date) return false;
      const due = parseApi(t.due_date).getTime();
      if (dueFilter === "overdue" && !(due < now && !t.completed_at)) return false;
      if (dueFilter === "soon" && !(due >= now && due <= soonCutoff)) return false;
    }
    return true;
  });

  const shown = isMobile && !everything ? filtered.slice(0, ON_A_PHONE) : filtered;
  const count = (n: number | undefined) => (n === undefined ? "" : ` ${n}`);
  const views: { value: TaskView; label: string }[] = [
    { value: "open", label: `Open${count(counters?.open_tasks_total)}` },
    { value: "soon", label: `Due soon${count(counters?.tasks_due_soon.length)}` },
    { value: "overdue", label: `Overdue${count(counters?.tasks_overdue.length)}` },
    { value: "completed", label: "Completed" },
    { value: "all", label: "All" },
  ];

  return (
    <div id="task-manager" className="scroll-mt-4 h-full">
      <WidgetCard
        title="Tasks"
        actions={
          <>
            <QuietSelect
              ariaLabel="Whose tasks"
              value={mineOnly ? "mine" : "all"}
              options={[{ value: "all", label: "Everyone" }, { value: "mine", label: "Mine" }]}
              onChange={(v) => setMineOnly(v === "mine")}
            />
            <Button size="sm" icon="plus" onClick={() => setCreating(true)}>
              New task
            </Button>
          </>
        }
      >
        <Segmented tabs size="sm" value={view} options={views} onChange={setView} ariaLabel="Which tasks" />
        {isLoading ? (
          <WidgetNote>Loading…</WidgetNote>
        ) : filtered.length === 0 ? (
          <WidgetNote>{view === "open" ? "No open tasks. All caught up." : "No tasks here."}</WidgetNote>
        ) : (
          <div className="-mx-4 mt-4 md:mt-3 md:max-h-128 md:overflow-y-auto">
            <RowList label="Tasks" className="!mx-0">
              {shown.map((t) => (
                <li key={t.id}>
                  <TaskRow
                    task={t}
                    canEdit={t.owner_user_id === user?.id || user?.role === "admin"}
                    onToggle={() => toggleComplete(t)}
                    onOpen={() => setEditing(t)}
                    onDelete={() => remove(t.id)}
                  />
                </li>
              ))}
            </RowList>
            {shown.length < filtered.length && (
              <Button variant="ghost" className="mt-1 w-full" onClick={() => setEverything(true)}>
                Show all {filtered.length}
              </Button>
            )}
          </div>
        )}
      </WidgetCard>
      {creating && <TaskDialog onClose={() => setCreating(false)} />}
      {editing && <TaskDialog task={editing} onClose={() => setEditing(null)} />}
    </div>
  );
}
