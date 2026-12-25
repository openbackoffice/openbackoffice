import { afterEach, describe, expect, it } from "vitest";
import { holdSessionActive, resetSessionHolds, sessionHeld } from "@/lib/sessionActivity";

afterEach(() => resetSessionHolds());

describe("session holds (MEET-1)", () => {
  it("is a counter: one release does not free another holder", () => {
    expect(sessionHeld()).toBe(false);
    const releaseA = holdSessionActive("recording");
    const releaseB = holdSessionActive("upload");
    releaseA();
    expect(sessionHeld()).toBe(true);
    releaseA(); // twice is harmless, and still does not free B
    expect(sessionHeld()).toBe(true);
    releaseB();
    expect(sessionHeld()).toBe(false);
  });
});
