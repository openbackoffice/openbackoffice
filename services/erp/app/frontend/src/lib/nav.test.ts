import { describe, expect, it } from "vitest";
import { applyNavOrder, canHide, resolveHidden, NAV_ITEMS, type NavItem } from "@/lib/nav";

/** Ordering and visibility are pure functions, and they are the two places
 *  where a small mistake is invisible on screen: a menu that renders is a menu
 *  that looks fine, whether or not it kept the promise its docstring makes. */

const items = (...paths: string[]): NavItem[] =>
  paths.map((to) => ({ to, label: to, icon: "dashboard" }));

describe("applyNavOrder", () => {
  it("applies a saved order", () => {
    const result = applyNavOrder(items("/a", "/b", "/c"), ["/c", "/a", "/b"]);
    expect(result.map((i) => i.to)).toEqual(["/c", "/a", "/b"]);
  });

  it("ignores a saved path that no longer exists", () => {
    const result = applyNavOrder(items("/a", "/b"), ["/gone", "/b", "/a"]);
    expect(result.map((i) => i.to)).toEqual(["/b", "/a"]);
  });

  it("puts an UNKNOWN entry with no predecessor first", () => {
    // The bug this session fixed. The old comparator returned 1 for an entry
    // with no rank, which sorts every unknown to the END — so each new module
    // landed at the bottom of the menu for everyone who had ever reordered,
    // while the docstring promised the opposite.
    const result = applyNavOrder(items("/new", "/a", "/b"), ["/b", "/a"]);
    expect(result.map((i) => i.to)).toEqual(["/new", "/b", "/a"]);
  });

  it("puts an unknown entry directly after the neighbour it was built after", () => {
    // NEIGHBOUR, not index — the distinction this test forced. `/x` is built
    // after `/a` and `/y` after `/b`; the user dragged `/b` to the front, so
    // `/y` follows it there. Re-inserting at the built-in INDEX would have put
    // both wherever the user's own sorting happened to leave that slot, which
    // says nothing about what belongs next to what.
    const result = applyNavOrder(items("/a", "/x", "/b", "/y"), ["/b", "/a"]);
    expect(result.map((i) => i.to)).toEqual(["/b", "/y", "/a", "/x"]);
  });

  it("keeps a RUN of new entries together and in its authored order", () => {
    const result = applyNavOrder(items("/a", "/x", "/y", "/b"), ["/b", "/a"]);
    expect(result.map((i) => i.to)).toEqual(["/b", "/a", "/x", "/y"]);
  });

  it("returns the built-in order when nothing is saved", () => {
    expect(applyNavOrder(items("/a", "/b"), null).map((i) => i.to)).toEqual(["/a", "/b"]);
    expect(applyNavOrder(items("/a", "/b"), []).map((i) => i.to)).toEqual(["/a", "/b"]);
  });
});

describe("resolveHidden", () => {
  it("falls back to the role default only while the user never decided", () => {
    expect([...resolveHidden(null, ["/knowledge"])]).toEqual(["/knowledge"]);
    expect([...resolveHidden(undefined, ["/knowledge"])]).toEqual(["/knowledge"]);
    // An empty array is a DECISION: show everything. Treating it as "nothing
    // stored" would re-apply the role default to somebody who had just
    // unhidden their last entry.
    expect([...resolveHidden([], ["/knowledge"])]).toEqual([]);
    expect([...resolveHidden(["/pos"], ["/knowledge"])]).toEqual(["/pos"]);
  });
});

describe("the registry", () => {
  it("never lets Settings be hidden", () => {
    // The escape hatch: Settings is where modules are granted, so an account
    // that could hide it could hide its own way back. It lives in the account
    // menu since FB6 and therefore is not in NAV_ITEMS at all — the rule is
    // asserted anyway, so a later session that puts it back inherits it.
    expect(canHide({ to: "/settings", label: "Settings", icon: "settings" })).toBe(false);
    expect(NAV_ITEMS.every((item) => item.to !== "/settings")).toBe(true);
  });

  it("gives every entry either a module or its own condition", () => {
    // An entry with neither would be visible to everybody, which is how a
    // module-gated screen ends up advertised to an account that gets a 403 on
    // it. "My page" is the deliberate case: gated by the employee link (D47).
    for (const item of NAV_ITEMS) {
      expect(Boolean(item.module) || Boolean(item.selfService)).toBe(true);
    }
  });
});
