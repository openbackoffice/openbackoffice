import { describe, expect, it } from "vitest";
import { draftingBlocker, styleAnchorSummary } from "@/lib/articleDrafts";

describe("styleAnchorSummary", () => {
  it("names an empty corpus rather than counting zero", () => {
    // A company with nothing published yet gets a draft written against the
    // voice alone. "0 articles used for tone" is technically true and reads
    // as a bug.
    expect(styleAnchorSummary(0)).toBe("No writing to take the tone from yet");
    expect(styleAnchorSummary(0, "4 personal, 2 from the site")).toBe(
      "No writing to take the tone from yet",
    );
  });

  it("names WHERE the tone came from when the server says", () => {
    // ⚠️ The whole point after the BLOG-3 run-through: the old sentence was
    // true and hid the finding. "the knowledge mount" and "the catalogue"
    // are the two states a reader has to be able to tell apart, because the
    // second one means the corpus fell away and nobody was told.
    expect(styleAnchorSummary(6, "4 personal, 2 from the site (knowledge mount)")).toBe(
      "Tone from 4 personal, 2 from the site (knowledge mount)",
    );
    expect(styleAnchorSummary(8, "8 published from the catalogue")).toBe(
      "Tone from 8 published from the catalogue",
    );
  });

  it("falls back to a count when the server said nothing", () => {
    // Defensive: an older response, or a field that did not travel.
    expect(styleAnchorSummary(1)).toBe("1 article used for tone");
    expect(styleAnchorSummary(6, "   ")).toBe("6 articles used for tone");
  });
});

describe("draftingBlocker", () => {
  it("asks for a save before it asks for a voice", () => {
    // Order matters: an unsaved draft cannot be drafted whatever the voice
    // says, and telling somebody to write a voice specification first would
    // send them on an errand that does not unblock the button.
    expect(draftingBlocker(null, false)).toContain("Save the draft first");
    expect(draftingBlocker(null, true)).toContain("Save the draft first");
  });

  it("names the missing voice on a saved entry", () => {
    expect(draftingBlocker("42", false)).toContain("no voice yet");
  });

  it("returns nothing when the button can run", () => {
    expect(draftingBlocker("42", true)).toBeNull();
  });
});
