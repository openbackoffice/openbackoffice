import { describe, expect, it } from "vitest";
import type { ChannelPost } from "@/lib/types";
import { firstUnreadPostId, unreadCountInWindow } from "@/lib/firstUnread";

const ME = 1;
const SOMEBODY_ELSE = 2;

function post(
  id: number,
  created_at: string,
  over: Partial<ChannelPost> = {},
): ChannelPost {
  return {
    id,
    channel_id: 1,
    author_user_id: SOMEBODY_ELSE,
    author_name: "Rupert",
    author_kind: "user",
    body_md: `post ${id}`,
    parent_id: null,
    created_at,
    edited_at: null,
    deleted: false,
    ...over,
  };
}

describe("firstUnreadPostId", () => {
  it("(i) returns null when everything is already read", () => {
    const rendered = [
      post(1, "2026-08-15T08:00:00"),
      post(2, "2026-08-15T09:00:00"),
    ];
    expect(firstUnreadPostId(rendered, "2026-08-15T10:00:00", ME)).toBeNull();
  });

  it("(ii) finds an unread post at the end", () => {
    const rendered = [
      post(1, "2026-08-15T08:00:00"),
      post(2, "2026-08-15T09:00:00"),
      post(3, "2026-08-15T11:00:00"),
    ];
    expect(firstUnreadPostId(rendered, "2026-08-15T10:00:00", ME)).toBe(3);
  });

  it("(iii) finds an unread REPLY that sits in the middle of the folded list", () => {
    // the operator’s case. Post 1 is old, post 9 is its brand-new reply, and
    // `threadPosts` renders the reply directly under its root — so the newest
    // message is NOT the last one on screen. An index-based anchor would point
    // at post 2 here, and a "scroll to the bottom" would skip the new message
    // entirely.
    const rendered = [
      post(1, "2026-08-15T08:00:00"),
      post(9, "2026-08-15T11:30:00", { parent_id: 1 }),
      post(2, "2026-08-15T09:00:00"),
      post(3, "2026-08-15T09:30:00"),
    ];
    const anchor = firstUnreadPostId(rendered, "2026-08-15T10:00:00", ME);
    expect(anchor).toBe(9);
    // The assertion that makes this test mean something: the anchor is NOT the
    // last rendered post. Without it the case would pass on an implementation
    // that simply returns the end of the list.
    expect(anchor).not.toBe(rendered[rendered.length - 1].id);
  });

  it("(iv) skips the reader's own posts and tombstones", () => {
    const rendered = [
      post(1, "2026-08-15T11:00:00", { author_user_id: ME }),
      post(2, "2026-08-15T11:10:00", { deleted: true, body_md: null }),
      post(3, "2026-08-15T11:20:00"),
    ];
    expect(firstUnreadPostId(rendered, "2026-08-15T10:00:00", ME)).toBe(3);
  });

  it("counts an assistant post as unread — the server counts it too", () => {
    const rendered = [
      post(1, "2026-08-15T11:00:00", {
        author_kind: "ai",
        author_user_id: null,
        author_name: "Juniper",
      }),
    ];
    expect(firstUnreadPostId(rendered, "2026-08-15T10:00:00", ME)).toBe(1);
  });

  it("treats a never-read channel as entirely unread, own posts aside", () => {
    const rendered = [
      post(1, "2026-08-15T08:00:00", { author_user_id: ME }),
      post(2, "2026-08-15T09:00:00"),
    ];
    expect(firstUnreadPostId(rendered, null, ME)).toBe(2);
  });
});

describe("unreadCountInWindow", () => {
  it("counts by the same rule, so it can be compared against the badge", () => {
    const rendered = [
      post(1, "2026-08-15T11:00:00", { author_user_id: ME }),   // own
      post(2, "2026-08-15T11:05:00", { deleted: true }),        // tombstone
      post(3, "2026-08-15T11:10:00"),
      post(4, "2026-08-15T11:20:00"),
      post(5, "2026-08-15T09:00:00"),                           // older than the mark
    ];
    expect(unreadCountInWindow(rendered, "2026-08-15T10:00:00", ME)).toBe(2);
  });
});
