import { describe, expect, it } from "vitest";
import { classifyDrag, swipeCommits } from "@/lib/swipe";

describe("classifyDrag", () => {
  it("waits until the finger has moved", () => {
    expect(classifyDrag(6, 4)).toBe("undecided");
  });
  it("leaves a list scrolling when the drag is mostly vertical", () => {
    expect(classifyDrag(12, 30)).toBe("scroll");
    // A diagonal is a scroll, too: taking it for a swipe is how rows get deleted
    // by somebody who only wanted to read on.
    expect(classifyDrag(20, 18)).toBe("scroll");
  });
  it("sees a sideways drag in both directions", () => {
    expect(classifyDrag(-30, 8)).toBe("swipe");
    expect(classifyDrag(30, -8)).toBe("swipe");
  });
});

describe("swipeCommits", () => {
  it("needs a third of a narrow row, and no more than 130px of a wide one", () => {
    expect(swipeCommits(-100, 320, 0)).toBe(false);
    expect(swipeCommits(-110, 320, 0)).toBe(true);
    expect(swipeCommits(140, 1000, 0)).toBe(true);
  });
  it("accepts a flick earlier, but never a twitch", () => {
    expect(swipeCommits(-60, 390, -1.2)).toBe(true);
    expect(swipeCommits(-30, 390, -3)).toBe(false);
  });
});
