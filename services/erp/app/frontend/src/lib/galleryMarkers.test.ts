import { describe, expect, it } from "vitest";
import {
  appendMarker,
  markerSummary,
  markersIn,
  resolveMarkers,
  stripMarkers,
} from "./galleryMarkers";
import type { ContentGallery } from "./types";

/** BLOG-3: the composer's live view of where each set of pictures sits.
 *
 *  ⚠️ **These rules are a MIRROR of the server's, not a second opinion.** The
 *  push re-derives all of it and refuses on its own terms; if the two ever
 *  disagree the server is right. The gates here exist so the screen never
 *  offers a push that will be rejected — which is the difference between a
 *  refusal a person understands and one that looks like a bug.
 */

function gallery(id: number, pictures: number, label = "Material"): ContentGallery {
  return {
    item_id: id,
    marker: `[gallery:${id}]`,
    label,
    occurred_at: "2026-07-09T10:00:00",
    assets: Array.from({ length: pictures }, (_, index) => ({
      id: id * 100 + index,
      kind: "image",
      url: `/media/content/${id}-${index}.png`,
      mime: "image/png",
      byte_size: 10,
      width: 64,
      height: 64,
      duration_s: null,
      alt_text: "A picture",
      ocr_excerpt: null,
      origin: "idea",
      origin_url: null,
      created_at: "2026-07-09T10:00:00",
      use_count: 1,
    })),
  };
}

describe("markersIn", () => {
  it("finds markers in order and keeps repeats", () => {
    expect(markersIn("a [gallery:7] b [gallery:8] c [gallery:7]")).toEqual([7, 8, 7]);
  });

  it("tolerates the space a model eventually writes", () => {
    // Mirrors the backend regex. Treating `[gallery: 7]` as absent would report
    // a cosmetic difference as a set of lost pictures.
    expect(markersIn("[gallery: 7]")).toEqual([7]);
  });

  it("does not accept a date as a key", () => {
    // The stub proposed `[gallery: 2026-08-10]`; two pieces of material on
    // production share 2026-07-09, so a date cannot identify one of them.
    expect(markersIn("[gallery:2026-07-09]")).toEqual([]);
  });

  it("survives an empty body", () => {
    expect(markersIn("")).toEqual([]);
  });
});

describe("stripMarkers", () => {
  it("takes the machinery out and closes the gap it leaves", () => {
    expect(stripMarkers("A.\n[gallery:7]\n\nB.")).toBe("A.\n\nB.");
  });

  it("leaves a body with no markers exactly as it is", () => {
    expect(stripMarkers("Just prose.")).toBe("Just prose.");
  });

  it("gives the catalogue a real heading for a caption-less article", () => {
    // The case that made this function necessary: a pulled article whose oldest
    // material had pictures and no words starts with a marker, and the timeline
    // falls back to the first line of the body when there is no title.
    expect(stripMarkers("[gallery:93]\n\nThe solar arrived.").split("\n")[0]).toBe(
      "The solar arrived.",
    );
  });

  it("does not carry state between calls", () => {
    // A shared /g regex would make the second call start mid-string.
    const body = "[gallery:1] a [gallery:2]";
    expect(stripMarkers(body)).toBe(stripMarkers(body));
    expect(markersIn(body)).toEqual(markersIn(body));
  });
});

describe("resolveMarkers", () => {
  it("is ready only when every gallery is placed exactly once", () => {
    const galleries = [gallery(7, 2), gallery(8, 1)];
    const state = resolveMarkers("A\n[gallery:7]\n\nB\n[gallery:8]", galleries);
    expect(state.ready).toBe(true);
    expect(state.unplaced).toEqual([]);
    expect(state.placements.map((p) => p.placed)).toEqual([true, true]);
  });

  it("reports a gallery whose marker is gone", () => {
    const galleries = [gallery(7, 2), gallery(8, 1)];
    const state = resolveMarkers("A\n[gallery:7]\n\nB", galleries);
    expect(state.ready).toBe(false);
    expect(state.unplaced.map((g) => g.item_id)).toEqual([8]);
    // The placement row is still there, so the screen can offer to put it back
    // rather than merely stating that something is wrong.
    expect(state.placements[1].placed).toBe(false);
  });

  it("reports a marker pointing at material the article does not have", () => {
    const state = resolveMarkers("[gallery:7]\n[gallery:99]", [gallery(7, 1)]);
    expect(state.unknown).toEqual([99]);
    expect(state.ready).toBe(false);
  });

  it("reports the same gallery twice", () => {
    const state = resolveMarkers("A\n[gallery:7]\n\nB\n[gallery:7]", [gallery(7, 1)]);
    expect(state.repeated).toEqual([7]);
    expect(state.placements[0].repeated).toBe(true);
    expect(state.ready).toBe(false);
  });

  it("is ready for an article with no material at all", () => {
    // A hand-written blog post has no galleries and is not therefore broken.
    const state = resolveMarkers("Just prose.", []);
    expect(state.ready).toBe(true);
    expect(state.placements).toEqual([]);
  });
});

describe("markerSummary", () => {
  it("names the unknown marker first, because it blocks first", () => {
    const state = resolveMarkers("[gallery:99]", [gallery(7, 1)]);
    expect(markerSummary(state)).toContain("[gallery:99]");
  });

  it("counts the pictures once everything is placed", () => {
    const state = resolveMarkers(
      "A\n[gallery:7]\n\nB\n[gallery:8]",
      [gallery(7, 2), gallery(8, 1)],
    );
    expect(markerSummary(state)).toBe(
      "2 galleries, 3 pictures, each with its own part of the text.",
    );
  });

  it("uses the singular for one gallery holding one picture", () => {
    const state = resolveMarkers("A\n[gallery:7]", [gallery(7, 1)]);
    expect(markerSummary(state)).toBe(
      "1 gallery, 1 picture, each with its own part of the text.",
    );
  });

  it("says what an article without material will do", () => {
    expect(markerSummary(resolveMarkers("Prose.", []))).toContain("one section");
  });

  it("says whose pictures would not arrive", () => {
    const state = resolveMarkers("A", [gallery(7, 2)]);
    expect(markerSummary(state)).toContain("no place in the text yet");
    expect(markerSummary(state)).toContain("its pictures");
  });
});

describe("appendMarker", () => {
  it("parks the marker at the end, visibly needing to be moved", () => {
    expect(appendMarker("Some prose.", "[gallery:7]")).toBe(
      "Some prose.\n\n[gallery:7]",
    );
  });

  it("does not leave a blank line in front of an empty article", () => {
    expect(appendMarker("", "[gallery:7]")).toBe("[gallery:7]");
  });

  it("does not stack blank lines on a body that already ends in one", () => {
    expect(appendMarker("Prose.\n\n", "[gallery:7]")).toBe("Prose.\n\n[gallery:7]");
  });
});
