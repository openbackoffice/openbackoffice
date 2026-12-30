import type { InfiniteData } from "@tanstack/react-query";
import type { InboxResponse, MailListItem } from "@/lib/types";

/** The loaded pages of a mail list with one mail changed, or taken out (`null`).
 *
 *  The counts move with it: `unread` stands on the filter, `total` decides whether
 *  there is another page to fetch. */
export function changeInPages(
  data: InfiniteData<InboxResponse>,
  id: number,
  change: (mail: MailListItem) => MailListItem | null,
): InfiniteData<InboxResponse> {
  const before = data.pages.flatMap((p) => p.items).find((m) => m.id === id);
  if (!before) return data;
  const after = change(before);
  const unread = (m: MailListItem | null) => (m && m.read_at === null && m.imap_folder === "INBOX" ? 1 : 0);
  const unreadBy = unread(after) - unread(before);
  const totalBy = after ? 0 : -1;
  return {
    ...data,
    pages: data.pages.map((page) => ({
      ...page,
      unread: Math.max(0, page.unread + unreadBy),
      total: Math.max(0, page.total + totalBy),
      items: page.items.flatMap((m) => (m.id === id ? (after ? [after] : []) : [m])),
    })),
  };
}
