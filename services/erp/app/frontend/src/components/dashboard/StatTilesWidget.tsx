import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "@/lib/api";
import StatTile from "@/components/dashboard/StatTile";

interface CockpitData {
  tasks_due_soon: { id: number }[];
  tasks_overdue: { id: number }[];
  open_tasks_total: number;
}

// The three task counters, extracted from the old fixed dashboard header into
// a widget (Session 10) — the operator’s protocol #10 wanted them hideable. Clicking
// still filters the embedded task manager (if that widget is enabled).
//
// 14-B: the row collapses to one column on narrow viewports and to two at the
// half-width span, so a counter never has to shrink its number to fit.
export default function StatTilesWidget({ span = 2 }: { span?: 1 | 2 }) {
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

  const cols = span === 2 ? "sm:grid-cols-3" : "sm:grid-cols-2 lg:grid-cols-3";

  return (
    <div className={`grid grid-cols-1 ${cols} gap-4 h-full`}>
      <StatTile
        label="Open tasks"
        value={data?.open_tasks_total}
        onClick={() => focusTasks()}
        title="Show all open tasks"
      />
      <StatTile
        label="Due soon (14d)"
        value={data?.tasks_due_soon.length}
        tone="text-accent-500"
        onClick={() => focusTasks("soon")}
        title="Show tasks due in the next 14 days"
      />
      <StatTile
        label="Overdue"
        value={data?.tasks_overdue.length}
        tone="text-red-500"
        onClick={() => focusTasks("overdue")}
        title="Show overdue tasks"
      />
    </div>
  );
}
