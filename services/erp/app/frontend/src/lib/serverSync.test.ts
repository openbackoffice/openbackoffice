import { describe, expect, it } from "vitest";
import { followServer } from "./serverSync";

describe("followServer", () => {
  it("takes a translation into a field nobody touched", () => {
    const seen = { body: "", body_de: "Heute…" };
    const out = followServer({ ...seen }, seen, { body: "Today…", body_de: "Heute…" });
    expect(out.next).toEqual({ body: "Today…" });
    expect(out.seen.body).toBe("Today…");
  });

  it("never overwrites what was typed", () => {
    const seen = { body: "", notes: "a" };
    const out = followServer({ body: "", notes: "a, typed" }, seen, { body: "", notes: "a\n\nidea" });
    expect(out.next).toEqual({});
    expect(out.seen.notes).toBe("a\n\nidea");
  });

  it("does nothing when the server did not move", () => {
    const seen = { body: "x" };
    expect(followServer({ body: "typed" }, seen, { body: "x" }).next).toEqual({});
  });
});
