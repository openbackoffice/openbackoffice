import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export const INDEMNITY_SETTINGS_KEY = ["indemnity-settings"] as const;

/** GS-IND-OFF: do guests confirm the indemnity online before arrival?
 *
 *  Off since 2026-10-10: the indemnity is signed on paper at check-in. Every
 *  screen that would OFFER the online form (a link to copy, "no indemnity yet",
 *  "send the reminder") asks this first. Screens that only SHOW a confirmed
 *  online indemnity do not: a matched form stays a fact about the stay.
 *
 *  Reads as off while loading, so a link never flashes up and disappears. */
export function useIndemnityOnline(): boolean {
  const { data } = useQuery<{ online: boolean }>({
    queryKey: INDEMNITY_SETTINGS_KEY,
    queryFn: () => api.get("/indemnity/settings").then((r) => r.data),
    staleTime: 5 * 60 * 1000,
  });
  return data?.online ?? false;
}
