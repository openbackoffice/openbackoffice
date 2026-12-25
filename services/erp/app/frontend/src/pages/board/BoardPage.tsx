import { shortCompanyName } from "@/lib/tenantFormat";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Board, BoardStage, Task } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { useTenants } from "@/components/TenantBadge";
import TenantBadge from "@/components/TenantBadge";
import TaskForm from "@/components/tasks/TaskForm";
import ProjectsModal from "@/components/board/ProjectsModal";
import { useProjects } from "@/lib/useProjects";
import { useTaskActions } from "@/components/tasks/useTaskActions";
import {
  contactHref, emptyTaskForm, formatDue, isInternalLink, linkLabel, taskToForm,
} from "@/lib/taskFormat";
import {
  Button,
  Card,
  FilterSheet,
  Modal,
  PageHeader,
  Select,
  Segmented,
  cx,
} from "@/components/ui";

// The task board (Session 22-B, D135).
//
// A VIEW of the tasks module, not a second store. Three things follow from that
// and none of them are cosmetic:
//
//   * "Done" is DERIVED from `completed_at` and is never stored as a stage, so
//     dropping a card there completes the task and travels the normal
//     completion path — a recurring task spawns its next instance exactly as it
//     does when you tick it off. Dragging OUT of Done clears the completion.
//   * The Done column has a WINDOW. Without one it would grow forever and this
//     would be an archive with three usable columns; the window is stated on
//     screen so a missing card reads as "older than that" rather than "lost".
//   * The screen sits on its OWN "board" permission since the 22-B feedback
//     round (D137). Moving a card goes through a narrow endpoint that accepts
//     only stage and project; CREATING and EDITING a task still needs
//     "dashboard", so those two controls are hidden for a board-only account
//     rather than left to fail when used.

const LANES: BoardStage[] = ["todo", "doing", "blocked", "done"];

const LANE_TONE: Record<BoardStage, string> = {
  todo: "text-gray-500",
  doing: "text-accent-700",
  blocked: "text-amber-700",
  done: "text-emerald-700",
};

const DONE_WINDOW_OPTIONS = [7, 14, 30, 90];

function BoardCard({
  task,
  dragging,
  onDragStart,
  onDragEnd,
  onMove,
  onOpen,
  onDelete,
  busy,
}: {
  task: Task;
  dragging: boolean;
  onDragStart: () => void;
  onDragEnd: () => void;
  onMove: (stage: BoardStage) => void;
  onOpen: () => void;
  onDelete: () => void;
  busy: boolean;
}) {
  const [confirmDelete, setConfirmDelete] = useState(false);
  const due = formatDue(task.effective_due_date ?? task.due_date);
  const overdue =
    task.completed_at === null &&
    task.due_date !== null &&
    new Date(task.due_date).getTime() < Date.now();

  return (
    <div
      draggable={!busy}
      onDragStart={(e) => {
        e.dataTransfer.effectAllowed = "move";
        // Firefox refuses to start a drag with an empty transfer.
        e.dataTransfer.setData("text/plain", String(task.id));
        onDragStart();
      }}
      onDragEnd={onDragEnd}
      className={cx(
        "group bg-card border border-border rounded-lg p-2.5 space-y-1.5 cursor-grab active:cursor-grabbing",
        dragging && "opacity-40",
      )}
    >
      <button
        type="button"
        onClick={onOpen}
        className="block w-full text-left text-sm text-gray-900 hover:text-accent-700 rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
      >
        <span className={cx(task.completed_at !== null && "line-through")}>{task.title}</span>
        {/* The description, in the same shape the task list has always shown it
            (TaskCard). Its absence here is not a cosmetic gap — it is the whole
            root cause of the FB10 durchspiel incident: two cards read "Pumba
            renovations", the board showed nothing else about them, and the operator
            deleted one as a duplicate. It was not one; the descriptions said
            "Lay tiles" and "Install toilets and toilet boxes".

            Clamped to three lines rather than truncated to a fixed length: a
            kanban column is narrow, and the first sentence is what
            distinguishes two cards — the rest is available one click away.

            NO `block` alongside `line-clamp-3`. Both set `display`, and CSS
            source order decides which wins, not the order in this attribute —
            `block` won, the clamp did nothing, and a long description then
            collapsed its own card to 22px wide and 4880px tall. That is the
            second time this round the same trap bit (the due-date field was
            `w-full` beating `flex-1`): two utilities, one property, and the
            class list looks like it says what it does not. */}
        {task.description && (
          <span className="mt-0.5 text-xs text-gray-500 break-words line-clamp-3">
            {task.description}
          </span>
        )}
      </button>

      {/* FB8. Two different things were wrong here and they compounded.
          The badge shows which of OUR companies owns the task (tenant A or
          tenant B), and on a "Send invoice X" card a reader looks at that spot
          for the CUSTOMER — so the card answered a question nobody asked and
          stayed silent on the one they did. The fallback made it worse by
          calling that spot "No company", which reads as "this invoice has no
          customer".
          Both are kept, because with two tenants "which of ours is billing" is
          real information; they are just labelled so they cannot be confused. */}
      <div className="flex items-center gap-1.5 flex-wrap">
        {task.tenant_id !== null ? (
          <TenantBadge tenantId={task.tenant_id} short />
        ) : (
          <span className="text-xs text-gray-400" title="Not tied to a company">
            Both companies
          </span>
        )}
        {task.contact_id !== null && task.contact_type !== null && (
          <Link
            to={contactHref(task.contact_type, task.contact_id)}
            onClick={(e) => e.stopPropagation()}
            className="text-xs text-accent-700 hover:underline truncate max-w-full"
            title="Open this contact"
          >
            {task.contact_name ?? "Linked contact"}
          </Link>
        )}
        {task.project_name && <span className="text-xs text-gray-400 truncate">{task.project_name}</span>}
        {task.visibility === "private" && <span className="text-xs text-gray-400">private</span>}
      </div>

      {/* The document the card is about, one click away. It was already in the
          payload (`TaskOut.links`) and rendered nowhere on the board, so the
          one card whose entire purpose is "open this and send it" could not
          open it. */}
      {task.links.filter(isInternalLink).slice(0, 1).map((url) => (
        <Link
          key={url}
          to={url}
          onClick={(e) => e.stopPropagation()}
          className="block text-xs text-accent-700 hover:underline truncate"
          title={url}
        >
          🔗 {linkLabel(url)}
        </Link>
      ))}

      <div className="flex items-center gap-2 flex-wrap">
        {due && (
          <span className={cx("text-xs", overdue ? "text-red-600 font-medium" : "text-gray-400")}>
            {overdue ? "overdue " : ""}
            {due}
          </span>
        )}
        {task.owner_name && <span className="text-xs text-gray-400 truncate">{task.owner_name}</span>}
        {/* Delete on the CARD, not only inside the edit dialog (the operator, FB10
            durchspiel). The tasks page has had one on its own card all along;
            the board is a second renderer of the same row and inherited none of
            its actions. Reveals on hover and on keyboard focus, like the pair
            on TaskCard — always-on it would compete with the title for a card
            this dense. */}
        {confirmDelete ? (
          <span className="ml-auto flex items-center gap-1.5">
            <button
              onClick={(e) => { e.stopPropagation(); onDelete(); }}
              className="text-xs text-red-600 hover:underline font-medium"
            >
              Delete
            </button>
            <button
              onClick={(e) => { e.stopPropagation(); setConfirmDelete(false); }}
              className="text-xs text-gray-400 hover:text-gray-700"
            >
              Keep
            </button>
          </span>
        ) : (
          <button
            onClick={(e) => { e.stopPropagation(); setConfirmDelete(true); }}
            aria-label={`Delete "${task.title}"`}
            className="ml-auto text-xs text-gray-400 hover:text-red-600 opacity-0 group-hover:opacity-100 focus-visible:opacity-100 transition-opacity"
          >
            Delete
          </button>
        )}
      </div>

      {/* The keyboard path, and the fallback when a drag feels fiddly. Native
          drag and drop has no keyboard equivalent at all, so a board that only
          drags is a board some people cannot use. */}
      <Select
        dense
        fluid
        className="w-full"
        aria-label={`Move "${task.title}" to another column`}
        value={task.stage}
        disabled={busy}
        onChange={(e) => onMove(e.target.value as BoardStage)}
      >
        <option value="todo">To do</option>
        <option value="doing">In progress</option>
        <option value="blocked">Blocked</option>
        <option value="done">Done</option>
      </Select>
    </div>
  );
}

export default function BoardPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const toast = useToast();
  const { user, can } = useAuth();
  // Creating and editing a task lives on the DASHBOARD key (D137). A board-only
  // account gets the board without those two controls, rather than buttons that
  // 403 when pressed.
  const canAuthor = can("dashboard", "manage");
  const tenants = useTenants();
  const projects = useProjects();

  const projectParam = searchParams.get("project");
  const tenantParam = searchParams.get("tenant") ?? "all";
  const ownerMe = searchParams.get("mine") === "1";
  const doneWindow = Number(searchParams.get("done_days") ?? 14);

  // Counts what NARROWS the board. The done-column window is deliberately not
  // in here: it decides how far back one lane reaches, and the common change to
  // it (14 → 30 days) shows MORE, so counting it would put a "filtered" badge on
  // a board that is showing extra.
  const activeFilterCount =
    (projectParam ? 1 : 0) + (tenantParam !== "all" ? 1 : 0) + (ownerMe ? 1 : 0);

  const [dragTaskId, setDragTaskId] = useState<number | null>(null);
  const [dropLane, setDropLane] = useState<BoardStage | null>(null);
  const [showProjects, setShowProjects] = useState(false);
  const [editTask, setEditTask] = useState<Task | null>(null);
  const [creatingIn, setCreatingIn] = useState<BoardStage | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const actions = useTaskActions(setFormError);

  function setParam(patch: Record<string, string | null>) {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        for (const [key, value] of Object.entries(patch)) {
          if (value === null || value === "") next.delete(key);
          else next.set(key, value);
        }
        return next;
      },
      { replace: true },
    );
  }

  const boardKey = ["board", projectParam, tenantParam, ownerMe, doneWindow] as const;
  const { data: board, isLoading } = useQuery<Board>({
    queryKey: boardKey,
    queryFn: () =>
      api
        .get("/tasks/board", {
          params: {
            project_id: projectParam ?? undefined,
            tenant: tenantParam === "all" ? undefined : tenantParam,
            owner_me: ownerMe || undefined,
            done_window_days: doneWindow,
          },
        })
        .then((r) => r.data),
  });

  const move = useMutation({
    // The NARROW endpoint (D137), not PUT /tasks/{id}: it is gated on the
    // "board" key and accepts only stage and project, which is what lets a
    // board-only account move cards without also holding the task editor.
    mutationFn: ({ taskId, stage }: { taskId: number; stage: BoardStage }) =>
      api.put(`/tasks/${taskId}/board`, { stage }),
    onSuccess: () => {
      // Every surface that shows tasks, not just this one: dropping a card in
      // Done completes the task, which the counters, the calendar and the task
      // manager all have an opinion about.
      queryClient.invalidateQueries({ queryKey: ["board"] });
      queryClient.invalidateQueries({ queryKey: ["tasks"] });
      queryClient.invalidateQueries({ queryKey: ["calendar"] });
      queryClient.invalidateQueries({ queryKey: ["cockpit"] });
      queryClient.invalidateQueries({ queryKey: ["projects"] });
    },
    onError: () => toast("Only the owner or an admin can move this task.", "error"),
  });

  function moveTask(task: Task, stage: BoardStage) {
    if (task.stage === stage) return;
    move.mutate({ taskId: task.id, stage });
  }

  const columns = board?.columns ?? [];

  // SNAG-1: a calendar entry links here as `/board?task=<id>` and this is what
  // makes that link keep its promise — the card opens instead of the person
  // landing on a board of 28 cards and hunting for the one they clicked.
  //
  // Before this, `calendar_aggregator` had no task URL to point at and sent
  // every task entry to "/", the dashboard. The link looked alive and went
  // nowhere near the task.
  const taskParam = searchParams.get("task");
  const deepLinked = useRef<string | null>(null);
  useEffect(() => {
    // `deepLinked` makes this fire ONCE per id: without it, closing the modal
    // would re-run the effect on the next render and reopen it, and the card
    // could not be dismissed.
    if (!taskParam || !board || deepLinked.current === taskParam) return;
    deepLinked.current = taskParam;
    const wanted = Number(taskParam);
    const found = columns.flatMap((c) => c.tasks).find((t) => t.id === wanted);
    if (found) setEditTask(found);
    // Says WHY it is not there. A task can be filtered out or sit behind the
    // Done window, and silence would read as a broken link.
    else toast("That task is not on the board right now. Check the filters or the Done window.", "error");
  }, [taskParam, board]);

  // Closing the card also drops `?task=` — otherwise a reload reopens it and
  // the URL keeps claiming a card is open when none is.
  function closeEdit() {
    setEditTask(null);
    if (searchParams.get("task")) setParam({ task: null });
  }
  const allTasks = columns.flatMap((column) => column.tasks);

  // SNAG-1: an empty Blocked lane took a full quarter of the board width to
  // say "0". On a four-lane grid every lane is 1fr, so the three lanes that do
  // carry work were each a third narrower than they had to be — and Blocked is
  // empty most of the time, which is the healthy state.
  //
  // It reappears by itself the moment something is blocked, so nothing is
  // hidden that matters. The way INTO the lane is the status dropdown on every
  // card, which is always visible; only drag-and-drop into an empty Blocked
  // lane is gone.
  //
  // Deliberately NOT shown while dragging: a lane that appears mid-drag moves
  // every other drop target sideways under the cursor.
  const visibleLanes = LANES.filter(
    (lane) => lane !== "blocked" || (columns.find((c) => c.key === "blocked")?.tasks.length ?? 0) > 0,
  );

  function handleDrop(stage: BoardStage) {
    setDropLane(null);
    const task = allTasks.find((t) => t.id === dragTaskId);
    setDragTaskId(null);
    if (task) moveTask(task, stage);
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="Board"
        actions={
          <>
            <Button onClick={() => setShowProjects(true)}>Projects</Button>
            {canAuthor && (
              <Button variant="primary" onClick={() => setCreatingIn("todo")}>
                New task
              </Button>
            )}
          </>
        }
      />

      {/* D160. Contiguous case: four sibling controls, all of them narrowing
          what the lanes show, and "New task" stays in the PageHeader where the
          primary action belongs. Above md `FilterSheet` renders its children
          and nothing else, so this row is byte-identical to what it was. */}
      <FilterSheet activeCount={activeFilterCount}>
        {/* `data-chrome`: this row is not inside a `StickyToolbar`, which is where
            the attribute usually comes from, so it carries its own (MOB-1). */}
        <div data-chrome="filters" className="flex items-center gap-3 flex-wrap max-md:flex-col max-md:items-stretch">
          <label className="flex items-center gap-1.5 text-xs text-gray-500">
            Project
            <Select
              dense
              value={projectParam ?? ""}
              onChange={(e) => setParam({ project: e.target.value || null })}
            >
              <option value="">All projects</option>
              {projects.map((project) => (
                <option key={project.id} value={project.id}>
                  {project.name}
                </option>
              ))}
            </Select>
          </label>

          <label className="flex items-center gap-1.5 text-xs text-gray-500">
            Company
            <Select
              dense
              value={tenantParam}
              onChange={(e) => setParam({ tenant: e.target.value === "all" ? null : e.target.value })}
            >
              <option value="all">Both</option>
              {tenants.map((tenant) => (
                <option key={tenant.id} value={tenant.id}>
                  {shortCompanyName(tenant.display_name)}
                </option>
              ))}
            </Select>
          </label>

          <Segmented
            size="sm"
            ariaLabel="Whose tasks"
            value={ownerMe ? "mine" : "everyone"}
            options={[
              { value: "everyone", label: "Everyone" },
              { value: "mine", label: "Mine" },
            ]}
            onChange={(value) => setParam({ mine: value === "mine" ? "1" : null })}
          />

          <label className="flex items-center gap-1.5 text-xs text-gray-500 ml-auto max-md:ml-0">
            Done column shows
            <Select
              dense
              value={String(doneWindow)}
              onChange={(e) => setParam({ done_days: e.target.value === "14" ? null : e.target.value })}
            >
              {DONE_WINDOW_OPTIONS.map((days) => (
                <option key={days} value={days}>
                  last {days} days
                </option>
              ))}
            </Select>
          </label>
        </div>
      </FilterSheet>

      {/* `min(15rem,100%)` on the lane grid: a bare minmax MINIMUM never gives
          way, so a 240px track in a narrower content area pushes the whole page
          sideways (23-D, from the operator’s phone test). */}
      {isLoading ? (
        <p className="text-sm text-gray-400">Loading the board…</p>
      ) : (
        <div className="grid gap-3 grid-cols-[repeat(auto-fit,minmax(min(15rem,100%),1fr))] items-start">
          {visibleLanes.map((lane) => {
            const column = columns.find((c) => c.key === lane);
            const tasks = column?.tasks ?? [];
            return (
              <Card
                key={lane}
                className={cx(
                  "p-2.5 space-y-2 border-2",
                  dropLane === lane ? "border-accent-500" : "border-transparent",
                )}
              >
                {/* The drop target is the whole column, including its empty
                    space, so an empty lane can still receive a card. */}
                <div
                  onDragOver={(e) => {
                    e.preventDefault();
                    if (dropLane !== lane) setDropLane(lane);
                  }}
                  onDragLeave={() => setDropLane((current) => (current === lane ? null : current))}
                  onDrop={(e) => {
                    e.preventDefault();
                    handleDrop(lane);
                  }}
                  className="space-y-2 min-h-32"
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <h2 className={cx("text-sm font-medium", LANE_TONE[lane])}>
                      {column?.label ?? lane}
                    </h2>
                    <span className="text-xs text-gray-400 tabular-nums">{tasks.length}</span>
                  </div>

                  {lane === "done" && (
                    <p className="text-xs text-gray-400">
                      Completed in the last {board?.done_window_days ?? doneWindow} days.
                    </p>
                  )}

                  {tasks.map((task) => (
                    <BoardCard
                      key={task.id}
                      task={task}
                      dragging={dragTaskId === task.id}
                      busy={move.isPending}
                      onDragStart={() => setDragTaskId(task.id)}
                      onDragEnd={() => {
                        setDragTaskId(null);
                        setDropLane(null);
                      }}
                      onMove={(stage) => moveTask(task, stage)}
                      onOpen={() => canAuthor && setEditTask(task)}
                      onDelete={async () => {
                        await actions.remove(task.id);
                        queryClient.invalidateQueries({ queryKey: ["board"] });
                      }}
                    />
                  ))}

                  {tasks.length === 0 && (
                    <p className="text-xs text-gray-400 py-2">
                      {lane === "done" ? "Nothing finished in this window." : "Empty."}
                    </p>
                  )}

                  {lane !== "done" && canAuthor && (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="w-full"
                      onClick={() => setCreatingIn(lane)}
                    >
                      + Add
                    </Button>
                  )}
                </div>
              </Card>
            );
          })}
        </div>
      )}

      {showProjects && <ProjectsModal onClose={() => setShowProjects(false)} />}

      {creatingIn && (
        <Modal title="New task" onClose={() => setCreatingIn(null)} wide>
          {formError && <p className="text-sm text-red-600 mb-3">{formError}</p>}
          <TaskForm
            initial={{
              ...emptyTaskForm(user?.default_tenant_id ?? null, null, user?.id ?? null),
              project_id: projectParam ? Number(projectParam) : null,
            }}
            saving={actions.saving}
            onCancel={() => setCreatingIn(null)}
            onSave={async (form) => {
              // The lane the card was added to travels with the create, so
              // "+ Add" in Blocked does not silently produce a To do card.
              const ok = await actions.create({ ...form }, creatingIn);
              if (ok) {
                queryClient.invalidateQueries({ queryKey: ["board"] });
                setCreatingIn(null);
              }
            }}
          />
        </Modal>
      )}

      {editTask && (
        <Modal title="Task" onClose={() => closeEdit()} wide>
          {formError && <p className="text-sm text-red-600 mb-3">{formError}</p>}
          <TaskForm
            initial={taskToForm(editTask)}
            saving={actions.saving}
            onCancel={() => closeEdit()}
            onSave={async (form) => {
              const ok = await actions.save(editTask.id, form);
              if (ok) {
                queryClient.invalidateQueries({ queryKey: ["board"] });
                closeEdit();
              }
            }}
            /* The board's only door into an existing task, so it is also the
               only place a duplicate card can be removed. `remove` invalidates
               the board query itself; closing the modal here is what makes the
               card disappear rather than linger over a deleted row. */
            onDelete={async () => {
              await actions.remove(editTask.id);
              closeEdit();
            }}
          />
        </Modal>
      )}
    </div>
  );
}
