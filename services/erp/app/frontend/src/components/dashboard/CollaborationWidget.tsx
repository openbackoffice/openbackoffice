import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { ChannelActivity } from "@/lib/types";
import { relativeTime } from "@/lib/collaborationFormat";
import type { WidgetComponentProps } from "@/components/dashboard/registry";
import { cx } from "@/components/ui";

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

  const unread = data.filter((row) => row.unread).length;

  return (
    <div className="min-h-32 flex flex-col">
      {isLoading ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : data.length === 0 ? (
        <div className="flex-1 flex flex-col items-center justify-center text-center">
          <p className="text-sm text-gray-500">Nothing posted yet.</p>
          <Link
            to="/collaboration"
            className="text-xs text-accent-600 underline hover:text-accent-900 mt-1"
          >
            Open streams
          </Link>
        </div>
      ) : (
        <>
          {unread > 0 && (
            <p className="text-xs text-gray-500 mb-1.5">
              <span className="font-semibold text-gray-900 tabular-nums">{unread}</span> unread
            </p>
          )}
          <ul className="space-y-1 flex-1">
            {data.map((row) => (
              <li key={row.post_id}>
                <Link
                  to={`/collaboration?channel=${row.channel_id}`}
                  className="block rounded-lg px-2 py-1.5 hover:bg-gray-100 transition-colors"
                >
                  <span className="flex items-center gap-1.5 min-w-0">
                    {row.unread && (
                      <span
                        aria-label="unread"
                        className="w-1.5 h-1.5 rounded-full bg-accent-500 flex-shrink-0"
                      />
                    )}
                    <span aria-hidden className="text-gray-400 text-xs">
                      {row.channel_is_private ? "🔒" : "#"}
                    </span>
                    <span
                      className={cx(
                        "text-xs truncate min-w-0",
                        row.unread ? "text-gray-900 font-semibold" : "text-gray-500",
                      )}
                    >
                      {row.channel_name}
                    </span>
                    <span className="ml-auto text-xs text-gray-400 whitespace-nowrap">
                      {relativeTime(row.created_at)}
                    </span>
                  </span>
                  <span className="block text-sm text-gray-700 truncate mt-0.5">
                    <span className="text-gray-500">
                      {row.author_kind === "ai" ? "✨ " : ""}
                      {row.author_name}:
                    </span>{" "}
                    {row.excerpt}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
          <Link
            to="/collaboration"
            className="text-xs text-accent-600 underline hover:text-accent-900 pt-1"
          >
            Open streams
          </Link>
        </>
      )}
    </div>
  );
}
