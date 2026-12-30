import { describe, expect, it } from "vitest";
import { takesShortcut } from "@/lib/useShortcuts";

const key = (over: Partial<Parameters<typeof takesShortcut>[0]> = {}) => ({
  key: "r",
  ctrlKey: false,
  metaKey: false,
  altKey: false,
  repeat: false,
  defaultPrevented: false,
  ...over,
});

describe("takesShortcut", () => {
  it("takes a plain key on the page", () => {
    expect(takesShortcut(key(), false, false)).toBe(true);
  });
  it("never while somebody is writing", () => {
    expect(takesShortcut(key(), true, false)).toBe(false);
  });
  it("never under a dialog", () => {
    expect(takesShortcut(key(), false, true)).toBe(false);
  });
  it("leaves the browser's own combinations alone", () => {
    expect(takesShortcut(key({ ctrlKey: true }), false, false)).toBe(false);
    expect(takesShortcut(key({ metaKey: true }), false, false)).toBe(false);
  });
  it("repeats only what moves: a held # must not empty the inbox", () => {
    expect(takesShortcut(key({ key: "j", repeat: true }), false, false)).toBe(true);
    expect(takesShortcut(key({ key: "#", repeat: true }), false, false)).toBe(false);
  });
});
