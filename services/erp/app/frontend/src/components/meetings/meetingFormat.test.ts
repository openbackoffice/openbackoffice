import { describe, expect, it } from "vitest";
import { MAX_SPEAKERS, speakersFromNames } from "./meetingFormat";

describe("speakersFromNames", () => {
  it("counts everyone listed, the recorder included", () => {
    expect(speakersFromNames("Lars, Rupert, Tobias")).toBe(3);
    expect(speakersFromNames("Lars; Rupert\nTobias,")).toBe(3);
    expect(speakersFromNames("Tobias")).toBe(1);
  });

  it("leaves Automatic when there is nothing to count or too much", () => {
    expect(speakersFromNames("")).toBeNull();
    expect(speakersFromNames(" , ;\n")).toBeNull();
    const many = Array.from({ length: MAX_SPEAKERS + 1 }, (_, i) => `P${i}`).join(", ");
    expect(speakersFromNames(many)).toBeNull();
  });
});
