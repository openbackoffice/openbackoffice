import { describe, expect, it } from "vitest";
import { firstWords, lineIsOffRecord, parseTranscript, partFor, rangeFromLines, speakerLabel } from "./meetingTranscript";

const LABELLED = [
  "[00:00:00] Speaker 1: Welcome to Oakhill.",
  "[00:00:04] Speaker 2: Thanks.",
  "[— recording resumed —]",
  "[01:02:03] no speaker here",
].join("\n");

describe("parseTranscript", () => {
  it("reads times, speakers and the resume marker", () => {
    expect(parseTranscript(LABELLED, true)).toEqual([
      { kind: "line", start: 0, speaker: 1, text: "Welcome to Oakhill." },
      { kind: "line", start: 4, speaker: 2, text: "Thanks." },
      { kind: "resumed" },
      { kind: "line", start: 3723, speaker: null, text: "no speaker here" },
    ]);
  });

  it("keeps 'Speaker 2:' as words in a transcript made without separation", () => {
    expect(parseTranscript("[00:00:01] Speaker 2: hold the mic", false)).toEqual([
      { kind: "line", start: 1, speaker: null, text: "Speaker 2: hold the mic" },
    ]);
  });

  it("names and first words", () => {
    const items = parseTranscript(LABELLED, true);
    expect(speakerLabel(2, { "2": "Jarek" })).toBe("Jarek");
    expect(speakerLabel(1, { "2": "Jarek" })).toBe("Speaker 1");
    expect(firstWords(items).get(2)).toEqual({ start: 4, text: "Thanks." });
  });
});

describe("partFor", () => {
  it("walks the parts by their lengths", () => {
    expect(partFor(10, [60, 30])).toEqual({ part: 0, offset: 10 });
    expect(partFor(70, [60, 30])).toEqual({ part: 1, offset: 10 });
    // Past the end stays in the last part.
    expect(partFor(200, [60, 30])).toEqual({ part: 1, offset: 140 });
  });

  it("stops at a part whose length is unknown", () => {
    expect(partFor(70, [Infinity, 30])).toEqual({ part: 0, offset: 70 });
    expect(partFor(70, [60, NaN, 30])).toEqual({ part: 1, offset: 10 });
  });
});

describe("off the record (INTERVIEW-1)", () => {
  const items = parseTranscript(
    [
      "[00:00:00] Speaker 1: How did it start?",
      "[00:00:05] Speaker 2: We bought the land.",
      "[00:00:40] Speaker 2: Off the record, the bank nearly closed us down.",
      "[00:00:50] Speaker 2: But we never gave up.",
    ].join("\n"),
    true,
  );

  it("a range covers whole lines, up to where the next one starts", () => {
    expect(rangeFromLines(items, 2, 2, 120)).toEqual({ start_seconds: 40, end_seconds: 50 });
    expect(rangeFromLines(items, 3, 1, 120)).toEqual({ start_seconds: 5, end_seconds: 51 });
  });

  it("a line touching a range is off the record, like the backend reads it", () => {
    const ranges = [{ start_seconds: 42, end_seconds: 45 }];
    expect(items.map((_, i) => lineIsOffRecord(items, i, ranges))).toEqual([false, false, true, false]);
  });
});
