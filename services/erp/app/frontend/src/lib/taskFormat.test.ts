import { describe, it, expect } from "vitest";
import {
  DEFAULT_DUE_TIME, emptyTaskForm, formatDue, splitDue, taskFormToPayload, taskToForm, withDueDate, withDueTime,
} from "@/lib/taskFormat";
import type { Task } from "@/lib/types";

/** FB10 Teil 2b — the due-date default, after the measurement.
 *
 * What the old single `datetime-local` did wrong: the native control pre-fills
 * the current time and emits more than one change event per pick, so the 09:00
 * snap was applied on the first event and overwritten on the second. Measured
 * on production: task 47 came out due 10:04, created 10:04:14 — the minute of
 * its own creation.
 *
 * These tests describe the replacement in terms of STATE, which is the point:
 * there is no event order left to get wrong.
 */
describe("splitDue", () => {
  it("splits a stored value and survives an empty one", () => {
    expect(splitDue("2026-08-20T14:30")).toEqual({ date: "2026-08-20", time: "14:30" });
    expect(splitDue("")).toEqual({ date: "", time: "" });
  });

  it("drops seconds the API may send back", () => {
    expect(splitDue("2026-08-20T14:30:00")).toEqual({ date: "2026-08-20", time: "14:30" });
  });
});

describe("withDueDate", () => {
  it("gives a brand-new due date the 09:00 default", () => {
    expect(withDueDate("", "2026-08-20")).toBe(`2026-08-20T${DEFAULT_DUE_TIME}`);
  });

  it("keeps a time the user already chose when only the day moves", () => {
    // The old bug in reverse: moving the date must not reset a deliberate time.
    expect(withDueDate("2026-08-20T14:30", "2026-08-21")).toBe("2026-08-21T14:30");
  });

  it("clearing the date clears the whole due date", () => {
    expect(withDueDate("2026-08-20T14:30", "")).toBe("");
  });
});

describe("withDueTime", () => {
  it("changes only the time", () => {
    expect(withDueTime("2026-08-20T09:00", "16:45")).toBe("2026-08-20T16:45");
  });

  it("falls back to the default instead of leaving midnight behind", () => {
    // A cleared time must not become 00:00: midnight local is 22:00 UTC the day
    // before, which is the timezone trap lib/datetime.ts documents.
    expect(withDueTime("2026-08-20T09:00", "")).toBe(`2026-08-20T${DEFAULT_DUE_TIME}`);
  });

  it("is a no-op while there is no date to hang the time on", () => {
    expect(withDueTime("", "16:45")).toBe("");
  });
});

describe("the measured regression", () => {
  it("never adopts the current clock time", () => {
    // Whatever the browser thinks the time is, picking a day yields 09:00.
    const picked = withDueDate("", "2026-08-12");
    expect(picked).toBe("2026-08-12T09:00");
    expect(splitDue(picked).time).not.toBe("10:04");
  });
});

describe("opening a task and saving it unchanged (MOB-MAIL)", () => {
  const roundTrip = (due_date: string | null) =>
    taskFormToPayload(taskToForm({ ...emptyTaskForm(1), links: [], due_date } as unknown as Task)).due_date;

  it("does not move the due time", () => {
    expect(roundTrip("2026-12-30T12:30:00")).toBe("2026-12-30T12:30:00");
    expect(roundTrip(null)).toBeNull();
  });

  it("keeps the day of a date that never had a time", () => {
    expect(roundTrip("2027-04-01T00:00:00")).toMatch(/^2027-04-01T/);
  });
});

describe("a due date in a list", () => {
  it("names the time only where somebody chose one", () => {
    expect(formatDue("2024-12-24T00:00:00")).not.toMatch(/:/);
    expect(formatDue("2024-12-24T09:00:00")).not.toMatch(/:/);
    expect(formatDue("2024-12-24T12:30:00")).toMatch(/:30/);
    expect(formatDue(null)).toBeNull();
  });
});
