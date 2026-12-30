import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import Icon from "@/components/Icon";
import { formatMailDate } from "@/lib/mailFormat";
import { Badge, ROW, RowList, RowText } from "@/components/ui";
import type { MailListItem } from "@/lib/types";

interface InboxPreview {
  items: MailListItem[];
  total: number;
  unread: number;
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
        <RowList>
          {data.items.map((m) => (
            <li key={m.id}>
              <Link to={`/mail?mail=${m.id}`} className={ROW}>
                <RowText
                  strong={!m.read_at}
                  title={
                    <>
                      {!m.read_at && (
                        <span aria-label="unread" className="mr-1.5 inline-block h-2 w-2 rounded-full bg-accent-500 align-middle" />
                      )}
                      {m.from_name || m.from_addr}
                    </>
                  }
                  aside={
                    <span className="flex items-center gap-1 text-xs text-gray-500">
                      {m.replied_at && <Icon name="reply" className="h-3.5 w-3.5" />}
                      {formatMailDate(m.received_at)}
                    </span>
                  }
                  sub={m.subject || "(no subject)"}
                />
              </Link>
            </li>
          ))}
        </RowList>
      )}
    </WidgetCard>
  );
}
