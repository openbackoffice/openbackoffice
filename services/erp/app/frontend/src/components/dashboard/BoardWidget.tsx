import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Board } from "@/lib/types";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";

// Session 22-B, the operator’s scope-sync: "das board lebt im eigenen modul, aber im
// dashboard-widget kann es schon auch anzeigbar sein."
//
// A count per lane and nothing else. The board itself is one click away, and a
// second draggable surface on the dashboard would be a second place where the
// same drop can go wrong — the tile answers "where does the work stand", the
// screen answers "move it".

export default function BoardWidget() {
  const { data, isLoading } = useQuery<Board>({
    // Matches the board page's own key shape (["board", project, tenant, mine,
    // window]) so the shared `board` prefix invalidates both together.
    queryKey: ["board", null, "all", false, 14],
    queryFn: () =>
      api.get("/tasks/board", { params: { done_window_days: 14 } }).then((r) => r.data),
    staleTime: 30_000,
  });

  const columns = data?.columns ?? [];

  return (
    <WidgetCard title="Board" linkTo="/board" linkLabel="Open the board">
      {isLoading ? (
        <WidgetNote>Loading…</WidgetNote>
      ) : (
        <div className="-mx-2 grid grid-cols-4">
          {columns.map((column) => (
            <Link
              key={column.key}
              to={`/board?lane=${column.key}`}
              title={column.key === "done" ? `Finished in the last ${data?.done_window_days ?? 14} days` : undefined}
              className="min-w-0 rounded-lg px-2 py-1.5 transition-colors hover:bg-card-raised focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
            >
              <span className="block text-2xl font-semibold tabular-nums text-gray-900">{column.tasks.length}</span>
              <span className="block truncate text-sm text-gray-500">{column.label}</span>
            </Link>
          ))}
        </div>
      )}
    </WidgetCard>
  );
}
