import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Board } from "@/lib/types";
import type { WidgetComponentProps } from "@/components/dashboard/registry";
import { cx } from "@/components/ui";

// Session 22-B, the operator’s scope-sync: "das board lebt im eigenen modul, aber im
// dashboard-widget kann es schon auch anzeigbar sein."
//
// A count per lane and nothing else. The board itself is one click away, and a
// second draggable surface on the dashboard would be a second place where the
// same drop can go wrong — the tile answers "where does the work stand", the
// screen answers "move it".

const LANE_TONE: Record<string, string> = {
  todo: "text-gray-900",
  doing: "text-accent-700",
  blocked: "text-amber-700",
  done: "text-emerald-700",
};

export default function BoardWidget({ span }: WidgetComponentProps) {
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
    <div className="min-h-32 flex flex-col">
      {isLoading ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : (
        <>
          <div
            className={cx(
              "grid gap-2 flex-1",
              span === 2 ? "grid-cols-4" : "grid-cols-2",
            )}
          >
            {columns.map((column) => (
              <Link
                key={column.key}
                to={`/board#${column.key}`}
                className="rounded-lg border border-border px-2 py-2 hover:bg-gray-100 transition-colors"
              >
                <span className="block text-xs text-gray-500 truncate">{column.label}</span>
                <span
                  className={cx(
                    "block text-xl font-semibold tabular-nums mt-0.5",
                    LANE_TONE[column.key] ?? "text-gray-900",
                  )}
                >
                  {column.tasks.length}
                </span>
              </Link>
            ))}
          </div>
          <p className="text-xs text-gray-400 pt-2">
            Done counts the last {data?.done_window_days ?? 14} days.{" "}
            <Link to="/board" className="text-accent-600 underline hover:text-accent-900">
              Open the board
            </Link>
          </p>
        </>
      )}
    </div>
  );
}
