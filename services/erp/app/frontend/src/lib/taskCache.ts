/* A task changed on the screen before the server has answered (MOB-MAIL, 2026-12-30).
 *
 * Ticking a task off waited for the write and then for up to four lists to come
 * back. On a phone that is a second in which nothing happens, and a second tap,
 * which undoes the first. The change is drawn at once instead, and drawn back if
 * the server refuses.
 *
 * These two functions are the drawing. They only ever touch the one task: a
 * second change that was made meanwhile has to survive the first one failing,
 * which it would not if a whole snapshot were put back. */

import type { Board, BoardStage, Task } from "@/lib/types";

/** What `PUT /tasks/{id}/board` does to a task. "Done" is the completion and not
 *  a stage of its own (D135). */
export function stagePatch(stage: BoardStage, now: string): Partial<Task> {
  return { stage, completed_at: stage === "done" ? now : null };
}

export function patchTask(tasks: Task[], id: number, patch: Partial<Task>): Task[] {
  return tasks.some((t) => t.id === id)
    ? tasks.map((t) => (t.id === id ? { ...t, ...patch } : t))
    : tasks;
}

/** The same on the board, where a task that changed its stage also changes its
 *  column. It arrives at the top, where the eye is after a move. */
export function patchBoard(board: Board, id: number, patch: Partial<Task>): Board {
  const task = board.columns.flatMap((c) => c.tasks).find((t) => t.id === id);
  if (!task) return board;
  const next = { ...task, ...patch };
  return {
    ...board,
    columns: board.columns.map((column) => {
      const here = column.tasks.some((t) => t.id === id);
      if (here && column.key === next.stage) return { ...column, tasks: patchTask(column.tasks, id, patch) };
      if (here) return { ...column, tasks: column.tasks.filter((t) => t.id !== id) };
      if (column.key === next.stage) return { ...column, tasks: [next, ...column.tasks] };
      return column;
    }),
  };
}
