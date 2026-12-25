import { describe, expect, it } from "vitest";
import {
  ALL_CHANNELS,
  CHANNEL_LIMITS,
  channelWarnings,
  limitsFor,
} from "./channelLimits";

/** SO-2 Teil D, Block 1 — the limits the composer used to keep to itself.
 *
 *  The boundary values are written out rather than derived from the constants,
 *  on purpose: a test that computes its expectation from the thing under test
 *  passes whatever the constant becomes. 280 and 281 are typed here so that
 *  changing the number breaks a line somebody has to read.
 */
describe("what each channel accepts", () => {
  it("knows every channel the catalogue has", () => {
    // Mirrors `CHANNELS` in backend/app/models/content.py. If a fifth channel
    // arrives, this line fails before the composer starts calling it limitless.
    expect([...ALL_CHANNELS]).toEqual(["facebook", "instagram", "x", "website"]);
    for (const channel of ALL_CHANNELS) {
      expect(CHANNEL_LIMITS[channel]).toBeDefined();
    }
  });

  it("never treats an unknown channel as limitless", () => {
    // ⚠️ The failure mode this file is shaped around. Silence would be read as
    // "nothing to worry about", which is the one thing we cannot claim.
    expect(limitsFor("threads")).toBeNull();

    const warnings = channelWarnings(["threads"], 0, "hello");
    expect(warnings).toHaveLength(1);
    expect(warnings[0].tone).toBe("danger");
    expect(warnings[0].text).toContain("No limits are recorded here");
  });

  it("records Instagram's minimum as a minimum and Facebook's as none", () => {
    // Measured in the adapters, not looked up: `social_post_to_instagram`
    // refuses without a picture, `social_post_to_facebook` has a text-only
    // branch that posts to /feed.
    expect(CHANNEL_LIMITS.instagram.minImages).toBe(1);
    expect(CHANNEL_LIMITS.facebook.minImages).toBe(0);
  });
});

describe("TOR A-1 — seven pictures on X", () => {
  it("says how many go out and how many do not", () => {
    const warnings = channelWarnings(["x"], 7, "a caption");
    const cut = warnings.find((w) => w.id === "max-images-x");
    expect(cut).toBeDefined();
    expect(cut?.text).toContain("X takes 4 pictures");
    expect(cut?.text).toContain("the first 4 go out and 3 do not");
  });

  it("stays quiet at exactly four", () => {
    expect(channelWarnings(["x"], 4, "a caption")).toEqual([]);
  });

  it("counts one dropped picture in the singular", () => {
    const warnings = channelWarnings(["x"], 5, "a caption");
    expect(warnings[0].text).toContain("1 does not");
  });
});

describe("TOR A-2 — the picture minimum, still there and now accurate", () => {
  it("warns for Instagram with nothing attached", () => {
    const warnings = channelWarnings(["instagram"], 0, "a caption");
    expect(warnings).toHaveLength(1);
    expect(warnings[0].text).toBe(
      "Instagram will not accept a post without a picture or video. Add one before this goes out.",
    );
  });

  it("does NOT warn for Facebook alone, because Facebook posts text", () => {
    // ⚠️ The old warning named both. `social_post_to_facebook` posts a
    // text-only message to /feed, so naming Facebook was a false statement
    // about our own system — the class of bug this project keeps paying for
    // in the other direction ("nothing is published from here yet").
    expect(channelWarnings(["facebook"], 0, "a caption")).toEqual([]);
  });

  it("names only the channels that actually refuse", () => {
    const warnings = channelWarnings(["facebook", "instagram"], 0, "a caption");
    expect(warnings[0].text).toContain("Instagram will not accept");
    expect(warnings[0].text).not.toContain("Facebook");
  });

  it("lets a video satisfy Instagram's minimum, because it posts as a Reel", () => {
    // SOCIAL-VIDEO-1. Until 2026-10-25 the bot dropped videos and this very
    // case was the warning.
    expect(channelWarnings(["instagram"], 0, "a caption", 1)).toEqual([]);
  });
});

describe("SOCIAL-VIDEO-1 — a post is pictures OR one video", () => {
  it("says the pictures stay behind when a video is attached", () => {
    const warnings = channelWarnings(["facebook", "x"], 3, "a caption", 1);
    expect(warnings.map((w) => w.id)).toEqual(["video-alone"]);
    expect(warnings[0].text).toContain("The other 3 files stay behind.");
  });

  it("counts a second video as left behind, in the singular", () => {
    const warnings = channelWarnings(["instagram"], 0, "a caption", 2);
    expect(warnings[0].text).toContain("The other 1 file stays behind.");
  });

  it("drops the 'first 4 of 7' line, which a video makes untrue", () => {
    const ids = channelWarnings(["x"], 7, "a caption", 1).map((w) => w.id);
    expect(ids).not.toContain("max-images-x");
  });

  it("stays quiet for one video and nothing else", () => {
    expect(channelWarnings(["facebook", "instagram", "x"], 0, "short", 1)).toEqual([]);
  });

  it("says nothing about videos for a WordPress-only draft, which no bot posts", () => {
    const ids = channelWarnings(["website"], 2, "an article", 1).map((w) => w.id);
    expect(ids).not.toContain("video-alone");
  });
});

describe("TOR A-3 — X's 280 characters, with the values written out", () => {
  it("stays quiet at exactly 280", () => {
    expect(channelWarnings(["x"], 1, "a".repeat(280))).toEqual([]);
  });

  it("warns at 281 and says how much to cut", () => {
    const warnings = channelWarnings(["x"], 1, "a".repeat(281));
    expect(warnings).toHaveLength(1);
    expect(warnings[0].tone).toBe("danger");
    expect(warnings[0].text).toContain("X allows 280 characters and this text has 281");
    expect(warnings[0].text).toContain("shorten it by 1");
  });

  it("leaves the other channels out of it", () => {
    // Only X checks a length in our adapters. Warning about Facebook here
    // would invent a rule.
    expect(channelWarnings(["facebook", "instagram"], 2, "a".repeat(5000))).toEqual([]);
  });
});

describe("WordPress is a dead end and says so", () => {
  it("warns that the bot can only draft there", () => {
    const warnings = channelWarnings(["website"], 0, "an article");
    expect(warnings).toHaveLength(1);
    expect(warnings[0].tone).toBe("danger");
    expect(warnings[0].text).toContain("cannot be published from here");
  });
});

describe("several channels at once", () => {
  it("reports each channel's own problem", () => {
    // Seven pictures and 300 characters, going to all three social channels:
    // X loses three pictures AND refuses the text, Instagram is fine, Facebook
    // is fine.
    const warnings = channelWarnings(["facebook", "instagram", "x"], 7, "a".repeat(300));
    expect(warnings.map((w) => w.id).sort()).toEqual(["max-chars-x", "max-images-x"]);
  });

  it("says nothing at all when everything fits", () => {
    expect(channelWarnings(["facebook", "instagram", "x"], 3, "short")).toEqual([]);
  });
});
