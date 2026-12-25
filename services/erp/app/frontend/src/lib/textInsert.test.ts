import { describe, expect, it } from "vitest";
import {
  imagesMarker,
  insertBlock,
  insertInline,
  markdownLink,
  placedPictureIds,
  youtubeId,
} from "./textInsert";

describe("insertBlock", () => {
  it("puts a marker on its own line in the middle of a paragraph", () => {
    const text = "First sentence. Second sentence.";
    const out = insertBlock(text, 15, imagesMarker([4, 5]));
    expect(out.text).toBe("First sentence.\n\n[images:4,5]\n\nSecond sentence.");
    expect(out.text.slice(0, out.cursor)).toBe("First sentence.\n\n[images:4,5]\n\n");
  });

  it("does not stack blank lines that are already there", () => {
    expect(insertBlock("A\n\nB", 3, "[image:1]").text).toBe("A\n\n[image:1]\n\nB");
    expect(insertBlock("", 0, "[image:1]").text).toBe("[image:1]\n");
    expect(insertBlock("A", 1, "[image:1]").text).toBe("A\n\n[image:1]\n");
  });
});

describe("links", () => {
  it("builds a Markdown link and adds the scheme", () => {
    expect(markdownLink("our reels", "instagram.com/example/reels")).toBe(
      "[our reels](https://instagram.com/example/reels)",
    );
    expect(markdownLink("", "https://fern42.example/")).toBe("[fern42.example/](https://fern42.example/)");
  });

  it("refuses what cannot be a web link", () => {
    expect(markdownLink("x", "")).toBeNull();
    expect(markdownLink("x", "javascript:alert(1)")).toBeNull();
    expect(markdownLink("x", "two words")).toBeNull();
  });

  it("replaces the selection", () => {
    const out = insertInline("See here now", 4, 8, "[here](https://a.b)");
    expect(out.text).toBe("See [here](https://a.b) now");
  });
});

describe("youtubeId", () => {
  it("reads every link shape YouTube hands out", () => {
    for (const link of [
      "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s",
      "youtu.be/dQw4w9WgXcQ?si=abc",
      "https://youtube.com/shorts/dQw4w9WgXcQ",
      "https://m.youtube.com/embed/dQw4w9WgXcQ",
      "dQw4w9WgXcQ",
    ]) {
      expect(youtubeId(link), link).toBe("dQw4w9WgXcQ");
    }
  });

  it("refuses what is not a video", () => {
    expect(youtubeId("https://www.youtube.com/@Example/shorts")).toBeNull();
    expect(youtubeId("https://vimeo.com/123456789")).toBeNull();
    expect(youtubeId("")).toBeNull();
  });
});

it("finds every placed picture", () => {
  expect([...placedPictureIds("[image:3]\n[images:4, 5]\n[gallery:9]")]).toEqual([3, 4, 5]);
});
