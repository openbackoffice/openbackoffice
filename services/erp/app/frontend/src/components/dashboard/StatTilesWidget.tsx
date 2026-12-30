import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "@/lib/api";
import { cx } from "@/components/ui";

interface CockpitData {
  tasks_due_soon: { id: number }[];
  tasks_overdue: { id: number }[];
  open_tasks_total: number;
}

// The three task counters, extracted from the old fixed dashboard header into
// a widget (Session 10) — the operator’s protocol #10 wanted them hideable. Clicking
// still filters the embedded task manager (if that widget is enabled).
//
// Three numbers side by side at every width (MOB-MAIL). As cards under each other
// they filled a phone screen before the first task.
export default function StatTilesWidget() {
  const [, setParams] = useSearchParams();
  const { data } = useQuery<CockpitData>({
    queryKey: ["cockpit"],
    queryFn: () => api.get("/cockpit").then((r) => r.data),
    refetchInterval: 60_000,
  });

  function focusTasks(due?: "overdue" | "soon") {
    setParams((p) => {
      p.set("status", "open");
      if (due) p.set("due", due); else p.delete("due");
      return p;
    });
    requestAnimationFrame(() =>
      document.getElementById("task-manager")?.scrollIntoView({ behavior: "smooth", block: "start" })
    );
  }

  const tiles = [
    { label: "Open tasks", value: data?.open_tasks_total, tone: "text-gray-900", due: undefined },
    { label: "Due soon", value: data?.tasks_due_soon.length, tone: "text-gray-900", due: "soon" as const },
    { label: "Overdue", value: data?.tasks_overdue.length, tone: "text-red-600", due: "overdue" as const },
  ];

  return (
    <div className="grid h-full grid-cols-3 divide-x divide-border overflow-hidden rounded-xl border border-border bg-card">
      {tiles.map((tile) => (
        <button
          key={tile.label}
          type="button"
          onClick={() => focusTasks(tile.due)}
          className="min-w-0 px-3 py-2.5 text-left transition-colors hover:bg-card-raised focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent-500 md:px-4 md:py-3"
        >
          {/* Red only when there is something to be red about. */}
          <span className={cx("block text-2xl font-semibold tabular-nums", tile.value ? tile.tone : "text-gray-900")}>
            {tile.value ?? "–"}
          </span>
          <span className="block truncate text-sm text-gray-500">{tile.label}</span>
        </button>
      ))}
    </div>
  );
}
