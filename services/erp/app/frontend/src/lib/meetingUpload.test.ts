import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import {
  STALE_AFTER_MS,
  abandonedRecordings,
  confirmationMatches,
  manifestHash,
  sha256Hex,
} from "@/lib/meetingUpload";
import type { RecordingMeta } from "@/lib/meetingStore";

/** MEET-1 — the rules that decide when a phone may delete a meeting. */

describe("manifestHash", () => {
  it("is the server's hash: sha256 of the chunk digests joined by newlines", async () => {
    const a = await sha256Hex(new TextEncoder().encode("A".repeat(100)));
    const b = await sha256Hex(new TextEncoder().encode("B".repeat(50)));
    expect(a).toBe(createHash("sha256").update("A".repeat(100)).digest("hex"));
    const expected = createHash("sha256").update(`${a}\n${b}`).digest("hex");
    expect(await manifestHash([a, b])).toBe(expected);
  });
});

describe("confirmationMatches", () => {
  const local = { total_bytes: 220, manifest_sha256: "abc" };
  it("deletes only on a confirmed byte-for-byte match", () => {
    expect(confirmationMatches(local, { confirmed: true, total_bytes: 220, manifest_sha256: "abc" })).toBe(true);
  });
  it("keeps the copy on any difference", () => {
    expect(confirmationMatches(local, { confirmed: false, total_bytes: 220, manifest_sha256: "abc" })).toBe(false);
    expect(confirmationMatches(local, { confirmed: true, total_bytes: 219, manifest_sha256: "abc" })).toBe(false);
    expect(confirmationMatches(local, { confirmed: true, total_bytes: 220, manifest_sha256: "abd" })).toBe(false);
  });
});

describe("abandonedRecordings", () => {
  const now = Date.parse("2026-10-15T10:00:00Z");
  const meta = (over: Partial<RecordingMeta>): RecordingMeta => ({
    public_id: "p", user_id: 1, target_type: "person", target_id: 1, target_label: "X",
    title: "", participants: "", consent_confirmed_at: "", started_at: "2026-10-15T09:00:00Z",
    mime_type: "audio/webm", state: "recording", chunk_count: 3, total_bytes: 10,
    duration_seconds: 45, gaps: [], last_saved_at: "2026-10-15T09:50:00Z", ...over,
  });
  it("finds a recording whose page died, not the live one or someone else's", () => {
    const dead = meta({ public_id: "dead" });
    const live = meta({ public_id: "live" });
    const fresh = meta({ public_id: "fresh", last_saved_at: new Date(now - STALE_AFTER_MS / 2).toISOString() });
    const other = meta({ public_id: "other", user_id: 2 });
    const finished = meta({ public_id: "fin", state: "finished" });
    const found = abandonedRecordings([dead, live, fresh, other, finished], 1, "live", now);
    expect(found.map((m) => m.public_id)).toEqual(["dead"]);
  });
});
