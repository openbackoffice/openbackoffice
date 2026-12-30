import { describe, expect, it } from "vitest";
import { changeInPages } from "@/lib/mailPages";
import type { InboxResponse, MailListItem } from "@/lib/types";

const mail = (id: number, over: Partial<MailListItem> = {}): MailListItem => ({
  id,
  tenant_id: 1,
  account_key: "a",
  imap_folder: "INBOX",
  subject: `Mail ${id}`,
  from_addr: "a@example.com",
  from_name: null,
  to_addrs: [],
  snippet: null,
  thread_id: `t${id}`,
  received_at: "2026-12-30T08:00:00",
  read_at: null,
  replied_at: null,
  starred: false,
  attachment_count: 0,
  ...over,
});

const data = (...pages: MailListItem[][]) => ({
  pageParams: pages.map((_, i) => i * 50),
  pages: pages.map((items): InboxResponse => ({ items, total: 9, unread: 3 })),
});

describe("changeInPages", () => {
  it("changes one mail wherever it stands and leaves the others alone", () => {
    const before = data([mail(1)], [mail(2), mail(3)]);
    const after = changeInPages(before, 3, (m) => ({ ...m, starred: true }));
    expect(after.pages[1].items.map((m) => m.starred)).toEqual([false, true]);
    expect(after.pages[0].items[0]).toBe(before.pages[0].items[0]);
    expect(after.pages[0].total).toBe(9);
  });

  it("counts a mail that was read", () => {
    const after = changeInPages(data([mail(1)]), 1, (m) => ({ ...m, read_at: "2026-12-30T09:00:00" }));
    expect(after.pages[0].unread).toBe(2);
  });

  it("does not count a sent mail as unread, although it has no read date", () => {
    const after = changeInPages(data([mail(1, { imap_folder: "Sent" })]), 1, () => null);
    expect(after.pages[0].unread).toBe(3);
  });

  it("takes a mail out of every page's count, so the next page starts right", () => {
    const after = changeInPages(data([mail(1), mail(2)], [mail(3)]), 2, () => null);
    expect(after.pages.map((p) => p.items.length)).toEqual([1, 1]);
    expect(after.pages.map((p) => p.total)).toEqual([8, 8]);
    expect(after.pages[0].unread).toBe(2);
  });

  it("returns the same object when the mail is not in this list", () => {
    const before = data([mail(1)]);
    expect(changeInPages(before, 99, () => null)).toBe(before);
  });
});
