import { describe, expect, it } from "vitest";
import { patchBoard, patchTask, stagePatch } from "@/lib/taskCache";
import type { Board, Task } from "@/lib/types";

const task = (id: number, stage: Task["stage"]) =>
  ({ id, title: `Task ${id}`, stage, completed_at: null }) as Task;

const board: Board = {
  done_window_days: 14,
  columns: [
    { key: "todo", label: "To do", tasks: [task(1, "todo"), task(2, "todo")] },
    { key: "doing", label: "In progress", tasks: [task(3, "doing")] },
    { key: "done", label: "Done", tasks: [] },
  ],
};

const ids = (b: Board) => b.columns.map((c) => c.tasks.map((t) => t.id));

describe("a task on the screen before the server has answered", () => {
  it("moves to the top of the column it was dropped on", () => {
    expect(ids(patchBoard(board, 2, stagePatch("doing", "now")))).toEqual([[1], [2, 3], []]);
  });

  it("is completed by landing in Done, and open again by leaving it", () => {
    const done = patchBoard(board, 1, stagePatch("done", "2026-12-30T10:00:00Z"));
    expect(done.columns[2].tasks[0].completed_at).toBe("2026-12-30T10:00:00Z");
    expect(patchBoard(done, 1, stagePatch("todo", "x")).columns[0].tasks[0].completed_at).toBeNull();
  });

  it("goes back alone: a change made meanwhile stays", () => {
    const both = patchBoard(patchBoard(board, 1, stagePatch("done", "now")), 3, stagePatch("done", "now"));
    expect(ids(patchBoard(both, 1, { stage: "todo", completed_at: null }))).toEqual([[1, 2], [], [3]]);
  });

  it("leaves a list alone that does not hold the task", () => {
    expect(patchBoard(board, 99, stagePatch("done", "now"))).toBe(board);
    const list = [task(1, "todo")];
    expect(patchTask(list, 99, { title: "x" })).toBe(list);
  });
});
