import { describe, expect, it } from "vitest";
import { appendTag, normaliseTag, tagsInText, textHasTag } from "./hashtags";

describe("TOR C-2 — a click appends, a second click does not double it", () => {
  it("appends to an empty text", () => {
    expect(appendTag("", "fern42")).toBe("#fern42");
  });

  it("appends after existing text with one space", () => {
    expect(appendTag("Sunset over the ridge.", "goldenhour")).toBe(
      "Sunset over the ridge. #goldenhour",
    );
  });

  it("does not add the same tag twice", () => {
    const once = appendTag("Sunset. #goldenhour", "goldenhour");
    expect(once).toBe("Sunset. #goldenhour");
  });

  it("treats different casing as the same tag", () => {
    // ⚠️ The channels do. A composer that inserted #Riverbend next to
    // #riverbend would produce a post with a visible duplicate.
    expect(appendTag("Out here. #Riverbend", "riverbend")).toBe("Out here. #Riverbend");
    expect(appendTag("Out here. #riverbend", "Riverbend")).toBe("Out here. #riverbend");
  });

  it("does not mistake a longer tag for a shorter one", () => {
    // #riverbend is a prefix of #riverbendsouthafrica. A substring check
    // would refuse to insert the second because the first is present.
    const text = "Out here. #riverbendsouthafrica";
    expect(appendTag(text, "riverbend")).toBe(
      "Out here. #riverbendsouthafrica #riverbend",
    );
  });

  it("keeps the casing the list carries", () => {
    expect(appendTag("Morning.", "GardenRoute")).toBe("Morning. #GardenRoute");
  });

  it("accepts a tag written with its hash and does not double it", () => {
    expect(appendTag("Morning.", "#fynbos")).toBe("Morning. #fynbos");
  });

  it("does not leave a double space behind trailing whitespace", () => {
    expect(appendTag("Morning.   ", "fynbos")).toBe("Morning. #fynbos");
    expect(appendTag("Morning.\n\n", "fynbos")).toBe("Morning. #fynbos");
  });

  it("ignores an empty tag rather than writing a bare hash", () => {
    expect(appendTag("Morning.", "  ")).toBe("Morning.");
    expect(appendTag("Morning.", "#")).toBe("Morning.");
  });
});

describe("TOR C-3 — a hand-typed tag outside the list is left alone", () => {
  it("survives an append of a different tag", () => {
    // ⚠️ The measured case: #LookoutPoint went out on 2026-08-22 and is on no
    // list. The bot's cleaner would have removed it. This composer must not.
    const text = "Morning light over the terrace at Fern42 #LookoutPoint";
    const after = appendTag(text, "riverbend");
    expect(after).toBe("Morning light over the terrace at Fern42 #LookoutPoint #riverbend");
    expect(after).toContain("#LookoutPoint");
  });

  it("is reported as present, so the screen can say it is in use", () => {
    expect(textHasTag("… #LookoutPoint", "lookoutpoint")).toBe(true);
  });
});

describe("reading the tags out of a text", () => {
  it("finds them all, lowercased", () => {
    expect([...tagsInText("A #Riverbend and a #Gardenroute and #LookoutPoint")]).toEqual([
      "riverbend",
      "gardenroute",
      "lookoutpoint",
    ]);
  });

  it("returns nothing for a text without tags", () => {
    expect(tagsInText("Nothing to see here.").size).toBe(0);
  });

  it("does not treat a mid-word hash as a tag", () => {
    expect([...tagsInText("issue no.#42 and a#b")]).toEqual(["42", "b"]);
  });

  it("normalises the way the table stores a tag", () => {
    expect(normaliseTag("  #GardenRoute ")).toBe("gardenroute");
    expect(normaliseTag("##fern42")).toBe("fern42");
  });
});
