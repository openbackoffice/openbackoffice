import { shortCompanyName } from "@/lib/tenantFormat";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Board, BoardStage, Task } from "@/lib/types";
import Icon from "@/components/Icon";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { useTenants } from "@/components/TenantBadge";
import TaskDialog from "@/components/tasks/TaskDialog";
import TaskRow from "@/components/tasks/TaskRow";
import ProjectsModal from "@/components/board/ProjectsModal";
import { useProjects } from "@/lib/useProjects";
import { useTaskActions } from "@/components/tasks/useTaskActions";
import { useIsMobile } from "@/lib/useIsMobile";
import {
  Button,
  FilterSheet,
  ICON_BUTTON,
  PageHeader,
  RowList,
  Select,
  Segmented,
  SkeletonRows,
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

const DONE_WINDOW_OPTIONS = [7, 14, 30, 90];

export default function BoardPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();
  const { can } = useAuth();
  // Creating and editing a task lives on the DASHBOARD key (D137). A board-only
  // account gets the board without those two controls, rather than buttons that
  // 403 when pressed.
  const canAuthor = can("dashboard", "manage");
  const isMobile = useIsMobile();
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
  const actions = useTaskActions();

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
  // hidden that matters. The way INTO the lane is ⋯ on every card; only
  // drag-and-drop into an empty Blocked lane is gone.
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
    if (task) actions.move(task, stage);
  }

  // A phone shows one lane at a time, and the other two or three as a word with
  // a number above it. Stacked, "In progress" started below the last of the to-dos.
  const laneParam = searchParams.get("lane") as BoardStage | null;
  const lane = laneParam && visibleLanes.includes(laneParam) ? laneParam : "todo";
  const tasksIn = (stage: BoardStage) => columns.find((c) => c.key === stage)?.tasks ?? [];
  const labelOf = (stage: BoardStage) => columns.find((c) => c.key === stage)?.label ?? stage;

  const row = (task: Task) => (
    <TaskRow
      task={task}
      card
      onToggle={() => actions.move(task, task.completed_at ? "todo" : "done")}
      onOpen={canAuthor ? () => setEditTask(task) : undefined}
      onMove={(stage) => actions.move(task, stage)}
      onDelete={canAuthor ? () => actions.remove(task.id) : undefined}
    />
  );
  const empty = (stage: BoardStage) => (stage === "done" ? "Nothing finished in this time." : "Nothing here.");

  return (
    <div className="space-y-4">
      <PageHeader
        title="Board"
        actions={
          <>
            <Button onClick={() => setShowProjects(true)}>Projects</Button>
            {canAuthor && (
              <Button variant="primary" icon="plus" onClick={() => setCreatingIn(isMobile && lane !== "done" ? lane : "todo")}>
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
            <Select
              dense
              aria-label="Project"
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

            <Select
              dense
              aria-label="Company"
              value={tenantParam}
              onChange={(e) => setParam({ tenant: e.target.value === "all" ? null : e.target.value })}
            >
              <option value="all">All companies</option>
              {tenants.map((tenant) => (
                <option key={tenant.id} value={tenant.id}>
                  {shortCompanyName(tenant.display_name)}
                </option>
              ))}
            </Select>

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

            <Select
              dense
              aria-label="How far back Done reaches"
              className="md:ml-auto"
              value={String(doneWindow)}
              onChange={(e) => setParam({ done_days: e.target.value === "14" ? null : e.target.value })}
            >
              {DONE_WINDOW_OPTIONS.map((days) => (
                <option key={days} value={days}>
                  Done: last {days} days
                </option>
              ))}
            </Select>
        </div>
      </FilterSheet>

      {isMobile ? (
        <>
          <Segmented
            tabs
            ariaLabel="Lane"
            value={lane}
            options={visibleLanes.map((stage) => ({
              value: stage,
              label: isLoading ? labelOf(stage) : `${labelOf(stage)} ${tasksIn(stage).length}`,
            }))}
            onChange={(stage) => setParam({ lane: stage === "todo" ? null : stage })}
          />
          {isLoading ? (
            <SkeletonRows />
          ) : tasksIn(lane).length === 0 ? (
            <p className="py-8 text-center text-sm text-gray-500">{empty(lane)}</p>
          ) : (
            <RowList label={labelOf(lane)}>
              {tasksIn(lane).map((task) => (
                <li key={task.id}>{row(task)}</li>
              ))}
            </RowList>
          )}
        </>
      ) : isLoading ? (
        <p className="text-sm text-gray-400">Loading the board…</p>
      ) : (
        // `min(11rem,100%)`: a bare minmax MINIMUM never gives way, so a track in a
        // narrower content area pushes the whole page sideways (23-D). 11 and not 15,
        // so that all four lanes stand side by side on a 1366 laptop.
        <div className="grid gap-4 grid-cols-[repeat(auto-fit,minmax(min(11rem,100%),1fr))]">
          {visibleLanes.map((stage) => (
            // The drop target is the whole column, including its empty space, so
            // an empty lane can still receive a card.
            <section
              key={stage}
              aria-label={labelOf(stage)}
              onDragOver={(e) => {
                e.preventDefault();
                if (dropLane !== stage) setDropLane(stage);
              }}
              onDragLeave={() => setDropLane((current) => (current === stage ? null : current))}
              onDrop={(e) => {
                e.preventDefault();
                handleDrop(stage);
              }}
              className={cx("min-h-32 space-y-2 rounded-xl p-1 -m-1 transition-colors", dropLane === stage && "bg-accent-50")}
            >
              <div className="flex h-8 items-center gap-2 px-1">
                <h2 className="text-sm font-semibold text-gray-900">{labelOf(stage)}</h2>
                <span className="text-sm text-gray-500 tabular-nums">{tasksIn(stage).length}</span>
                {stage !== "done" && canAuthor && (
                  <button
                    type="button"
                    onClick={() => setCreatingIn(stage)}
                    aria-label={`Add a task to ${labelOf(stage)}`}
                    className={cx(ICON_BUTTON, "ml-auto")}
                  >
                    <Icon name="plus" className="h-4 w-4" />
                  </button>
                )}
              </div>
              {tasksIn(stage).map((task) => (
                <div
                  key={task.id}
                  draggable
                  onDragStart={(e) => {
                    e.dataTransfer.effectAllowed = "move";
                    // Firefox refuses to start a drag with an empty transfer.
                    e.dataTransfer.setData("text/plain", String(task.id));
                    setDragTaskId(task.id);
                  }}
                  onDragEnd={() => {
                    setDragTaskId(null);
                    setDropLane(null);
                  }}
                  className={cx(
                    "cursor-grab rounded-lg border border-border bg-card active:cursor-grabbing",
                    dragTaskId === task.id && "opacity-40",
                  )}
                >
                  {row(task)}
                </div>
              ))}
              {tasksIn(stage).length === 0 && <p className="px-1 py-2 text-sm text-gray-500">{empty(stage)}</p>}
            </section>
          ))}
        </div>
      )}

      {showProjects && <ProjectsModal onClose={() => setShowProjects(false)} />}

      {creatingIn && (
        <TaskDialog
          stage={creatingIn}
          projectId={projectParam ? Number(projectParam) : null}
          onClose={() => setCreatingIn(null)}
        />
      )}
      {editTask && <TaskDialog task={editTask} onClose={closeEdit} />}
    </div>
  );
}
