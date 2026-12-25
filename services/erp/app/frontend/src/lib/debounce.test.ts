import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { debounce } from "./debounce";

describe("debounce", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("reports one pause, not every keystroke", () => {
    const seen: string[] = [];
    const d = debounce((v: string) => seen.push(v), 300);
    for (const v of ["b", "be", "bel", "bell", "bella"]) {
      d.call(v);
      vi.advanceTimersByTime(100);
    }
    expect(seen).toEqual([]);
    vi.advanceTimersByTime(300);
    expect(seen).toEqual(["bella"]);
  });

  it("flushes on demand and cancels without calling", () => {
    const seen: string[] = [];
    const d = debounce((v: string) => seen.push(v), 300);
    d.call("a");
    d.flush();
    expect(seen).toEqual(["a"]);
    d.flush();
    expect(seen).toEqual(["a"]);
    d.call("b");
    d.cancel();
    vi.advanceTimersByTime(1000);
    expect(seen).toEqual(["a"]);
  });
});
