import { describe, expect, it } from "vitest";
import { SCOPES, scopeBadge } from "./tokenScopes";

/** SO-2 Teil C, Nachtrag — the drift that shipped and the guard against it.
 *
 *  The backend gained a third scope and this screen kept offering two. The
 *  first half below would have caught that; the SECOND half is the one that
 *  matters, because it is the only part that still holds when a FOURTH scope
 *  arrives and nobody remembers this file.
 */
describe("token scopes on screen", () => {
  it("offers every scope the backend accepts", () => {
    // Mirrors `TOKEN_SCOPES` in backend/app/models/api_token.py. Written out
    // rather than derived: a list compared against itself proves nothing, and
    // the point is that somebody adding a scope has to walk past this line.
    expect(SCOPES.map((s) => s.value)).toEqual(["read", "propose", "publish", "whatsapp"]);
  });

  it("says out loud what publish may do, including what it may NOT", () => {
    const publish = SCOPES.find((s) => s.value === "publish");
    expect(publish?.hint).toContain("cannot");
  });

  it("never calls an unknown scope 'read only'", () => {
    // ⚠️ The actual bug, in one line. A `publish` token used to render as
    // "read only" — the calmest label on the page, on the only credential that
    // writes a domain row. An unrecognised scope must name itself and warn.
    const unknown = scopeBadge("delete-everything");
    expect(unknown.label).toBe("delete-everything");
    expect(unknown.tone).toBe("danger");

    const empty = scopeBadge("");
    expect(empty.label).toBe("unknown scope");
    expect(empty.tone).toBe("danger");
  });

  it("marks both writing scopes as writing", () => {
    expect(scopeBadge("read").tone).toBe("neutral");
    expect(scopeBadge("propose").tone).toBe("warning");
    expect(scopeBadge("publish").tone).toBe("warning");
    expect(scopeBadge("publish").label).toBe("read + publish");
    expect(scopeBadge("whatsapp").tone).toBe("warning");
  });
});
