import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { ChannelActivity } from "@/lib/types";
import { relativeTime } from "@/lib/collaborationFormat";
import type { WidgetComponentProps } from "@/components/dashboard/registry";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import Icon from "@/components/Icon";
import { ROW, RowList, RowText } from "@/components/ui";

// The Streams widget. Session 22-B built this over the `streams` placeholder;
// the 22-B feedback round then changed what it shows.
//
// It lists the LATEST posts, not only the unread ones (the operator: "immer die
// letzten beiträge"). The difference matters more than it sounds: an
// unread-only card is empty exactly when everything is calm, which is most of
// the time, so it spends most of its life saying nothing. Unread is still
// marked — a dot and the channel name in bold — because the notification job
// belongs to the sidebar badge, and this card is for reading.
//
// The key is still `streams` in the registry. That was true before this round
// for a technical reason (renaming would switch the card off for anyone who had
// the placeholder on) and is now also the honest name.

export default function CollaborationWidget({ span }: WidgetComponentProps) {
  const limit = span === 2 ? 10 : 6;
  const { data = [], isLoading } = useQuery<ChannelActivity[]>({
    queryKey: ["channel-activity", limit],
    queryFn: () => api.get("/channels/activity", { params: { limit } }).then((r) => r.data),
    refetchInterval: 60_000,
    staleTime: 20_000,
  });

  return (
    <WidgetCard title="Streams" linkTo="/collaboration" linkLabel="Open streams">
      {isLoading ? (
        <WidgetNote>Loading…</WidgetNote>
      ) : data.length === 0 ? (
        <WidgetNote>Nothing posted yet.</WidgetNote>
      ) : (
        <RowList>
          {data.map((row) => (
            <li key={row.post_id}>
              <Link to={`/collaboration?channel=${row.channel_id}`} className={ROW}>
                <RowText
                  strong={row.unread}
                  title={
                    <>
                      {row.unread && (
                        <span aria-label="unread" className="mr-1.5 inline-block h-2 w-2 rounded-full bg-accent-500 align-middle" />
                      )}
                      {row.channel_name}
                      {row.channel_is_private && <Icon name="lock" className="ml-1 inline h-3.5 w-3.5 text-gray-500" />}
                    </>
                  }
                  aside={<span className="text-xs text-gray-500">{relativeTime(row.created_at)}</span>}
                  sub={`${row.author_name}: ${row.excerpt}`}
                />
              </Link>
            </li>
          ))}
        </RowList>
      )}
    </WidgetCard>
  );
}
