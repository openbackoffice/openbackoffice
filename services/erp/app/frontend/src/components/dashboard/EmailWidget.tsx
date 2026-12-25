import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import { Badge, cx } from "@/components/ui";
import type { MailListItem } from "@/lib/types";

interface InboxPreview {
  items: MailListItem[];
  total: number;
  unread: number;
}

function timeAgo(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  const hours = Math.floor(diff / 3_600_000);
  if (hours < 1) return "now";
  if (hours < 24) return `${hours}h`;
  return `${Math.floor(hours / 24)}d`;
}

// Shared inbox preview. Mail is cross-tenant since D29 — every user sees the
// same inbox regardless of their default company (the per-user mailbox choice
// from the original session prompt died with that decision), so this widget
// needs no configuration. Currently that inbox is info@tenant B; the tenant A
// mailbox joins in phase 2 without changes here.
//
// 14-B: sender and subject are two lines. Both on one line meant the subject,
// the thing you actually scan for, was the first part to be truncated away.
// The unread count moved into the header, where it reads as the widget's
// status rather than as the first list row.
export default function EmailWidget() {
  const { data } = useQuery<InboxPreview>({
    queryKey: ["dashboard-inbox"],
    queryFn: () => api.get("/mail/inbox", { params: { limit: 5 } }).then((r) => r.data),
    refetchInterval: 60_000,
  });

  return (
    <WidgetCard
      title="Email"
      linkTo="/mail"
      linkLabel="Open mail"
      scroll
      actions={
        data && data.unread > 0 ? (
          <Badge tone="accent" title={`${data.total} messages in total`}>
            {data.unread} unread
          </Badge>
        ) : undefined
      }
    >
      {!data ? (
        <WidgetNote>Loading…</WidgetNote>
      ) : data.items.length === 0 ? (
        <WidgetNote>Inbox is empty.</WidgetNote>
      ) : (
        <div className="divide-y divide-border">
          {data.items.map((m) => {
            const isUnread = !m.read_at;
            return (
              <Link
                key={m.id}
                to="/mail"
                className="block px-1 py-1.5 rounded hover:bg-gray-100"
              >
                <div className="flex items-baseline gap-2 min-w-0">
                  {isUnread && (
                    <span className="w-1.5 h-1.5 rounded-full bg-accent-500 flex-shrink-0" aria-hidden />
                  )}
                  <span
                    className={cx(
                      "min-w-0 truncate text-sm",
                      isUnread ? "font-semibold text-gray-900" : "text-gray-700",
                    )}
                  >
                    {m.from_name || m.from_addr}
                  </span>
                  <span className="ml-auto whitespace-nowrap text-xs text-gray-400 flex-shrink-0">
                    {m.replied_at && <span title="Replied">↩ </span>}
                    {timeAgo(m.received_at)}
                  </span>
                </div>
                <p className={cx("text-xs truncate mt-0.5", isUnread ? "text-gray-500" : "text-gray-400")}>
                  {m.subject || "(no subject)"}
                </p>
              </Link>
            );
          })}
        </div>
      )}
    </WidgetCard>
  );
}
