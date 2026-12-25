import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Task } from "@/lib/types";
import { taskErrorMessage, taskFormToPayload, type TaskFormState } from "@/lib/taskFormat";

// Shared create/update/delete/toggle logic used by both the Tasks page and the
// Tasks section embedded on contact detail pages. Invalidates every query that
// reflects tasks (list, calendar, cockpit) so recurrence spawns and completions
// show up everywhere at once.
export function useTaskActions(onError: (msg: string | null) => void) {
  const qc = useQueryClient();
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

  async function toggleComplete(t: Task) {
    onError(null);
    try {
      await api.put(`/tasks/${t.id}`, { completed_at: t.completed_at ? null : new Date().toISOString() });
      invalidate();
    } catch (err) {
      onError(taskErrorMessage(err, "Only the owner or an admin can change this task."));
    }
  }

  async function remove(id: number) {
    onError(null);
    try {
      await api.delete(`/tasks/${id}`);
      invalidate();
    } catch (err) {
      onError(taskErrorMessage(err, "Only the owner or an admin can delete this task."));
    }
  }

  return { saving, create, save, toggleComplete, remove };
}
