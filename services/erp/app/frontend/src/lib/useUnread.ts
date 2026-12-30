import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Channel, InboxResponse } from "@/lib/types";

/** How many unread mails and posts wait behind a menu entry, by its path.
 *
 *  One hook for the sidebar and for the phone's bar. `paths` are the entries the
 *  menu actually shows: a hidden or forbidden module must not be asked at all.
 *
 *  Streams reads the same list its own screen loads, under the same query key,
 *  so opening the screen does not fire a second request. Muted channels count
 *  too: mute means "do not put this in front of me", and a total on a menu entry
 *  is the mildest surface there is. */
export function useUnread(paths: string[]): Record<string, number> {
  const mail = useQuery<InboxResponse>({
    queryKey: ["mail-unread-badge"],
    queryFn: () => api.get("/mail/inbox", { params: { limit: 1 } }).then((r) => r.data),
    refetchInterval: 60_000,
    staleTime: 55_000,
    enabled: paths.includes("/mail"),
  });
  const channels = useQuery<Channel[]>({
    queryKey: ["channels", false],
    queryFn: () => api.get("/channels").then((r) => r.data),
    refetchInterval: 60_000,
    staleTime: 20_000,
    enabled: paths.includes("/collaboration"),
  });
  return {
    "/mail": mail.data?.unread ?? 0,
    "/collaboration": (channels.data ?? []).reduce((sum, c) => sum + c.unread_count, 0),
  };
}
