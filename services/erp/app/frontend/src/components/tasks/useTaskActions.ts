import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { patchBoard, patchTask, stagePatch } from "@/lib/taskCache";
import type { Board, BoardStage, Task } from "@/lib/types";
import { taskErrorMessage, taskFormToPayload, type TaskFormState } from "@/lib/taskFormat";

/** Quick changes still on their way to the server, over all screens. The lists
 *  are read again when the last one has landed: reading after the first would
 *  bring back a state in which the second has not happened yet, and the row
 *  would jump. */
let underway = 0;

// Shared create/update/delete/toggle logic used by the Tasks widget, the board
// and the Tasks section on contact pages. Invalidates every query that reflects
// tasks (list, calendar, cockpit) so recurrence spawns and completions show up
// everywhere at once.
//
// `onError` is for the form that is open. What has no form open (ticking off,
// moving, deleting) happens on the screen at once and reports as a toast.
export function useTaskActions(onError: (msg: string | null) => void = () => {}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [saving, setSaving] = useState(false);

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["tasks"] });
    qc.invalidateQueries({ queryKey: ["calendar"] });
    qc.invalidateQueries({ queryKey: ["cockpit"] });
    // Session 22-B: the board is a fourth view of the same rows. It belongs
    // here rather than in the board page, so ticking a task off in the task
    // manager moves its card too.
    qc.invalidateQueries({ queryKey: ["board"] });
    qc.invalidateQueries({ queryKey: ["projects"] });
  }

  function draw(id: number, patch: Partial<Task>) {
    qc.setQueriesData<Task[]>({ queryKey: ["tasks"] }, (list) => list && patchTask(list, id, patch));
    qc.setQueriesData<Board>({ queryKey: ["board"] }, (board) => board && patchBoard(board, id, patch));
  }

  /** Draw it, send it, and draw it back if the server says no. */
  async function quick(task: Task, patch: Partial<Task>, send: () => Promise<unknown>, refused: string) {
    // A list already on its way back still knows the old state.
    await Promise.all([
      qc.cancelQueries({ queryKey: ["tasks"] }),
      qc.cancelQueries({ queryKey: ["board"] }),
    ]);
    draw(task.id, patch);
    underway += 1;
    try {
      await send();
    } catch (err) {
      draw(task.id, { stage: task.stage, completed_at: task.completed_at });
      toast(taskErrorMessage(err, refused), "error");
    } finally {
      underway -= 1;
      if (underway === 0) invalidate();
    }
  }

  /** `stage` is the board's lane (Session 22-B). Optional so every existing
   *  caller keeps the backend's own default ("todo") — a card added to the
   *  Blocked column must not quietly appear in To do. */
  async function create(f: TaskFormState, stage?: string): Promise<boolean> {
    setSaving(true);
    onError(null);
    try {
      await api.post("/tasks", { ...taskFormToPayload(f), ...(stage ? { stage } : {}) });
      invalidate();
      return true;
    } catch (err) {
      onError(taskErrorMessage(err, "Could not create task."));
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function save(id: number, f: TaskFormState): Promise<boolean> {
    setSaving(true);
    onError(null);
    try {
      await api.put(`/tasks/${id}`, taskFormToPayload(f));
      invalidate();
      return true;
    } catch (err) {
      onError(taskErrorMessage(err, "Only the owner or an admin can edit this task."));
      return false;
    } finally {
      setSaving(false);
    }
  }

  function toggleComplete(t: Task) {
    const completed_at = t.completed_at ? null : new Date().toISOString();
    return quick(
      t,
      // The lane it goes back to is stored on the server and not known here;
      // the list read afterwards puts it right.
      { completed_at, stage: completed_at ? "done" : "todo" },
      () => api.put(`/tasks/${t.id}`, { completed_at }),
      "Only the owner or an admin can change this task.",
    );
  }

  /** Through the NARROW endpoint (D137), not PUT /tasks/{id}: it is gated on the
   *  "board" key and accepts only stage and project, which is what lets a
   *  board-only account move cards without also holding the task editor. */
  function move(t: Task, stage: BoardStage) {
    if (t.stage === stage) return;
    return quick(
      t,
      stagePatch(stage, new Date().toISOString()),
      () => api.put(`/tasks/${t.id}/board`, { stage }),
      "Only the owner or an admin can move this task.",
    );
  }

  async function remove(id: number) {
    try {
      await api.delete(`/tasks/${id}`);
      invalidate();
    } catch (err) {
      toast(taskErrorMessage(err, "Only the owner or an admin can delete this task."), "error");
    }
  }

  return { saving, create, save, toggleComplete, move, remove };
}
