import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { UserBasic } from "@/lib/types";

// Active human users (id + name) for the task-assignee dropdown. Readable by any
// authenticated user — assigning a task to a teammate isn't an admin action.
export function useSelectableUsers() {
  const { data: users = [] } = useQuery<UserBasic[]>({
    queryKey: ["users-selectable"],
    queryFn: () => api.get("/users/selectable").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  return users;
}
