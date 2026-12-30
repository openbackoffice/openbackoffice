import { describe, expect, it } from "vitest";
import { breakableChunks } from "./mailTokens";

describe("breakableChunks", () => {
  it("leaves ordinary text alone", () => {
    const text = "Good day, we would like to check in at 14:00 tomorrow.";
    expect(breakableChunks(text)).toEqual([text]);
  });

  it("cuts a drawn rule, the case that made a Booking.com mail look empty", () => {
    const chunks = breakableChunks("═".repeat(80));
    expect(chunks.length).toBe(8);
    expect(Math.max(...chunks.map((c) => c.length))).toBe(10);
  });

  it("loses nothing, wherever the token sits", () => {
    const text = `See https://example.com/${"a".repeat(60)}?x=1 for the rest\n of it`;
    expect(breakableChunks(text).join("")).toBe(text);
    expect(breakableChunks(text).length).toBeGreaterThan(3);
  });

  it("never splits a character that takes two code units", () => {
    for (const chunk of breakableChunks("😀".repeat(40))) {
      expect(Array.from(chunk).every((c) => c === "😀")).toBe(true);
    }
  });
});
