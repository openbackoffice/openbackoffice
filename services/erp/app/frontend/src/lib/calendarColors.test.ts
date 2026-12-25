import { describe, expect, it } from "vitest";
import { CALENDAR_COLORS, CALENDAR_COLOR_STYLE, unitHex } from "./calendarColors";

describe("calendar colours", () => {
  it("are the validated categorical set, in its fixed order", () => {
    // docs/design-system.md → Data colour. The order is also the automatic
    // fallback (id % 8), so a unit without a colour keeps the one it had.
    expect(CALENDAR_COLORS.map((c) => CALENDAR_COLOR_STYLE[c].hex)).toEqual([
      "#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767",
    ]);
  });

  it("uses the unit's token, else the id rule", () => {
    expect(unitHex("green", 1)).toBe("#008300");
    expect(unitHex(null, 1)).toBe("#d95926");
    expect(unitHex("not-a-colour", 8)).toBe("#3987e5");
  });

  it("keeps Tobias' three key colours apart from the task and absence layers", async () => {
    const { CALENDAR_TYPE_STYLE } = await import("./calendarStyle");
    const used = new Set(["green", "red", "blue"].map((c) => CALENDAR_COLOR_STYLE[c as "green"].dot));
    expect(used.has(CALENDAR_TYPE_STYLE.task.dot)).toBe(false);
    expect(used.has(CALENDAR_TYPE_STYLE.absence.dot)).toBe(false);
  });
});
