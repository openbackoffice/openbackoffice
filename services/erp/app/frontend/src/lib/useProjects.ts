import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Project } from "@/lib/types";

/** Live projects for a picker (Session 22-B).
 *
 *  Archived ones are deliberately absent: a task that already sits in an
 *  archived project keeps its grouping, but nothing new should be filed into a
 *  folder somebody has closed. Pass `includeArchived` where the archive itself
 *  is the subject — the manage screen.
 *
 *  Gated on the DASHBOARD module like everything else about tasks (D135).
 */
export function useProjects(includeArchived = false) {
  const { data = [] } = useQuery<Project[]>({
    queryKey: ["projects", includeArchived],
    queryFn: () =>
      api
        .get("/projects", { params: includeArchived ? { include_archived: true } : undefined })
        .then((r) => r.data),
    staleTime: 60_000,
  });
  return data;
}
